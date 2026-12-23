package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestIsolatedUpload(t *testing.T) {
	const key = "private-test-fixture"
	var n atomic.Int32
	sink := httptest.NewServer(capacity(8, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n.Add(1)
		if r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" || r.URL.RawQuery != "" || r.Header.Get("X-Api-Key") != "" {
			t.Error("client secrets leaked into test transport")
		}
		if r.Header.Get("X-Bench-Mode") != "" || r.Header.Get("X-Bench-Synthetic") != "1" {
			t.Error("edge forwarded client routing headers")
		}
		originHandler{}.ServeHTTP(w, r)
	})))
	defer sink.Close()
	e := newEdge(sha256.Sum256([]byte(key)))
	e.target.Store(strings.TrimPrefix(sink.URL, "http://"))
	pub := httptest.NewServer(capacity(8, e))
	defer pub.Close()
	for _, path := range []string{"/v1/chat/completions", "/v1/messages", "/v1/responses"} {
		for _, mode := range []string{"off", "zstd"} {
			start := time.Now()
			body := []byte(`{"model":"bench-auto","stream":true,"input":"` + strings.Repeat("abc123", 65536) + `"}`)
			prefix := ""
			if mode == "off" {
				prefix = "/raw"
			}
			req, _ := http.NewRequest("POST", pub.URL+prefix+path+"?client=private", bytes.NewReader(body))
			req.Host = site
			req.Header.Set("Authorization", "Bearer "+key)
			req.Header.Set("Cookie", "unrelated=secret")
			req.Header.Set("X-Bench-Mode", "live")
			req.Header.Set("X-Bench-Synthetic", "0")
			resp, err := pub.Client().Do(req)
			if err != nil {
				t.Fatal(err)
			}
			if resp.StatusCode != 200 || resp.Header.Get("X-Bench-Sha256") != fmt.Sprintf("%x", sha256.Sum256(body)) {
				t.Fatal(path, mode, resp.StatusCode, "body integrity")
			}
			if (resp.Header.Get("X-Bench-Codec") == "zstd") != (mode == "zstd") {
				t.Fatal("wrong path codec")
			}
			br := bufio.NewReader(resp.Body)
			if _, err := br.ReadString('\n'); err != nil {
				t.Fatal(err)
			}
			first := time.Since(start)
			rest, err := io.ReadAll(br)
			resp.Body.Close()
			if err != nil || time.Since(start)-first < 200*time.Millisecond || !bytes.Contains(rest, []byte("模拟回显")) {
				t.Fatal("streaming not observed", err)
			}
		}
	}
	for _, tc := range []struct {
		method, path, credential string
		want                     int
	}{
		{"GET", "/v1/models", key, 200},
		{"GET", "/raw/v1/models", key, 200},
		{"GET", "/v1/models", "", 401},
		{"GET", "/v1/models", "invalid-test-fixture", 401},
		{"POST", "/v1/chat/completions", "invalid-test-fixture", 401},
		{"POST", "/v1/models", key, 404},
		{"GET", "/v1/chat/completions", key, 404},
		{"POST", "/api/v1/admin/usage", key, 404},
		{"POST", "/v1/responses/../admin", key, 404},
	} {
		req := httptest.NewRequest(tc.method, "https://"+site+tc.path, nil)
		if tc.credential != "" {
			req.Header.Set("Authorization", "Bearer "+tc.credential)
		}
		rec := httptest.NewRecorder()
		e.ServeHTTP(rec, req)
		if rec.Code != tc.want {
			t.Fatalf("%s %s = %d, want %d", tc.method, tc.path, rec.Code, tc.want)
		}
		if tc.want == 200 && !strings.Contains(rec.Body.String(), `"id":"bench-auto"`) {
			t.Fatal("missing synthetic model")
		}
	}
	if count := n.Load(); count != 6 {
		t.Fatalf("unexpected requests to test sink: %d", count)
	}
}
