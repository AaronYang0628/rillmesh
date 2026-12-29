package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"math/rand"
	"net/http/httptest"
	"strconv"
	"testing"
	"time"

	"github.com/klauspost/compress/zstd"
)

func TestAdaptiveBudget(t *testing.T) {
	var c compression
	if c.choose(maxBody, true) != standard {
		t.Fatal("must opt in")
	}
	c.canary = true
	if c.choose(maxBody, true) != pressure {
		t.Fatal("used unobserved capacity")
	}
	for _, sample := range []resources{{time.Now(), 60, 10}, {time.Now(), 1, 60}, {time.Now().Add(-6 * time.Second), 1, 5}} {
		c.sample.Store(&sample)
		if c.choose(maxBody, true) != pressure {
			t.Fatal("ignored resource limits")
		}
	}
	c.sample.Store(&resources{time.Now(), 5, 5})
	if c.choose(betterMin-1, true) != standard || c.choose(betterMin, false) != control ||
		c.choose(betterMin, true) != better || c.choose(maxBody, true) != better ||
		c.choose(maxBody, true) != busy || c.active.Load() != 2 {
		t.Fatal("bad canary assignment or exceeded two slots")
	}
}

func TestAdaptiveRoundTripAndCounters(t *testing.T) {
	var stats counters
	stats.codec.canary = true
	for _, arm := range []int{0, 7} {
		for _, size := range []int{betterMin, betterMin + 1, 1 << 20, maxBody} {
			stats.codec.sample.Store(&resources{time.Now(), 1, 1})
			data := make([]byte, size)
			rand.New(rand.NewSource(42)).Read(data)
			body := encodeUpload(io.NopCloser(bytes.NewReader(data)), int64(size), &stats, arm)
			req := httptest.NewRequest("POST", "/v1/responses", body)
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set(framing, strconv.Itoa(size))
			req.Header.Set("Content-Encoding", "zstd")
			if err := decode(req); err != nil {
				t.Fatal(err)
			}
			got, err := io.ReadAll(req.Body)
			if err != nil || !bytes.Equal(data, got) {
				t.Fatal("upload changed")
			}
		}
	}
	stats.codec.sample.Store(&resources{time.Now(), 1, 1})
	truncated := encodeUpload(io.NopCloser(bytes.NewReader([]byte("short"))), betterMin, &stats, 7)
	if _, err := io.ReadAll(truncated); err == nil {
		t.Fatal("truncated upload accepted")
	}
	response := httptest.NewRecorder()
	stats.codec.report(response, nil)
	var snapshot struct{ Days []dailyCompression }
	if err := json.Unmarshal(response.Body.Bytes(), &snapshot); err != nil || len(snapshot.Days) != 1 {
		t.Fatal("missing counters")
	}
	g := snapshot.Days[0].Groups
	if g[better].Completed != 4 || g[control].Completed != 4 || g[better].Aborted != 1 ||
		g[better].Paired != 4 || g[better].PairedDefault != g[control].Wire || g[better].PairedBetter != g[better].Wire ||
		g[better].Sizes != [8]uint64{0, 0, 1, 1, 1, 0, 0, 1} || g[better].SizePlain[7] != maxBody ||
		g[better].Wire+g[control].Wire != stats.wire.Load() || g[better].Plain+g[control].Plain != stats.plain.Load() ||
		g[better].WorkUS == 0 || stats.encoded.Load() != 8 || stats.codec.active.Load() != 0 {
		t.Fatalf("bad accounting: %+v", g)
	}
}

// Exercise the actual streaming path on synthetic tool transcripts.
func BenchmarkUpload(b *testing.B) {
	for _, mixed := range []bool{false, true} {
		var buf bytes.Buffer
		r := rand.New(rand.NewSource(42))
		buf.WriteString(`{"messages":[`)
		for buf.Len() < 1<<20 {
			if buf.Len() > len(`{"messages":[`) {
				buf.WriteByte(',')
			}
			buf.WriteString(`{"role":"tool","content":"`)
			for range 160 {
				buf.WriteString(" key_" + strconv.Itoa(r.Intn(2000)) + " result")
			}
			if mixed {
				blob := make([]byte, 3000)
				r.Read(blob)
				buf.WriteString(base64.StdEncoding.EncodeToString(blob))
			}
			buf.WriteString(`"}`)
		}
		buf.WriteString(`]}`)
		for _, arm := range []int{0, 4, 7} {
			name := "text"
			if mixed {
				name = "mixed"
			}
			name += map[int]string{0: "/default", 4: "/better", 7: "/paired"}[arm]
			b.Run(name, func(b *testing.B) {
				var stats counters
				stats.codec.canary = true
				dec, err := zstd.NewReader(nil, zstd.WithDecoderMaxWindow(1<<20))
				if err != nil {
					b.Fatal(err)
				}
				defer dec.Close()
				b.ReportAllocs()
				b.SetBytes(int64(buf.Len()))
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					stats.codec.sample.Store(&resources{time.Now(), 5, 5})
					src := encodeUpload(io.NopCloser(bytes.NewReader(buf.Bytes())), int64(buf.Len()), &stats, arm)
					raw, err := io.ReadAll(src)
					if err != nil {
						b.Fatal(err)
					}
					b.StopTimer()
					got, err := dec.DecodeAll(raw, nil)
					if err != nil || !bytes.Equal(got, buf.Bytes()) {
						b.Fatal("codec mismatch")
					}
					b.StartTimer()
				}
				b.StopTimer()
				b.ReportMetric(float64(stats.wire.Load())/float64(b.N), "wire-B/op")
				b.ReportMetric(float64(stats.wire.Load())*100/float64(stats.plain.Load()), "wire-%")
			})
		}
	}
}
