package main

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

type modelTestTransport func(*http.Request) (*http.Response, error)

func (f modelTestTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	return f(r)
}

func TestBigModelRelay(t *testing.T) {
	const testKey = "transport-fixture"
	const providerKey = "provider-fixture"
	const stream = "data: {\"choices\":[{\"delta\":{\"content\":\"fixture\"}}]}\n\ndata: [DONE]\n\n"
	body := []byte(`{"model":"glm-5.4","stream":true,"thinking":{"type":"enabled"},"messages":[{"role":"user","content":"` +
		strings.Repeat("upload-test\n", 25000) + `" }]}`)
	// Preserve the exact escaping and whitespace through both paths.
	body = bytes.ReplaceAll(body, []byte("\n"), []byte(`\n`))
	var requests atomic.Int32
	upstream := modelTestTransport(func(r *http.Request) (*http.Response, error) {
		requests.Add(1)
		got, err := io.ReadAll(r.Body)
		r.Body.Close()
		if err != nil || !bytes.Equal(got, body) || r.URL.String() != bigModelEndpoint ||
			r.Method != "POST" || r.Header.Get("Authorization") != "Bearer "+providerKey ||
			r.Header.Get("Content-Encoding") != "" || r.Header.Get("Cookie") != "" {
			return nil, fmt.Errorf("unexpected upstream request")
		}
		return &http.Response{StatusCode: 200, Header: http.Header{"Content-Type": {"text/event-stream"}},
			Body: io.NopCloser(strings.NewReader(stream))}, nil
	})
	socket := filepath.Join(t.TempDir(), "relay.sock")
	listener, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	adapter := &http.Server{Handler: bigModelHandler(providerKey, upstream)}
	defer adapter.Close()
	go adapter.Serve(listener)

	link := bigModelLink(socket)
	defer link.CloseIdleConnections()
	origin := httptest.NewServer(capacity(8, originHandler{bigModel: link}))
	defer origin.Close()
	edge := newEdge(sha256.Sum256([]byte(testKey)))
	edge.target.Store(strings.TrimPrefix(origin.URL, "http://"))
	public := httptest.NewServer(capacity(8, edge))
	defer public.Close()

	send := func(method, path, key string, payload []byte) (int, http.Header, string) {
		t.Helper()
		r, err := http.NewRequest(method, public.URL+path, bytes.NewReader(payload))
		if err != nil {
			t.Fatal(err)
		}
		r.Host = site
		r.Header.Set("Authorization", "Bearer "+key)
		r.Header.Set("Cookie", "client-only=true")
		r.Header.Set("X-Bench-GLM", "0")
		resp, err := public.Client().Do(r)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		data, err := io.ReadAll(resp.Body)
		if err != nil {
			t.Fatal(err)
		}
		return resp.StatusCode, resp.Header, string(data)
	}

	if status, _, list := send("GET", bigModelModels, testKey, nil); status != 200 ||
		!strings.Contains(list, `"id":"glm-5.4"`) {
		t.Fatal("GLM model discovery failed", status)
	}
	sha := fmt.Sprintf("%x", sha256.Sum256(body))
	for _, tc := range []struct{ path, codec string }{
		{bigModelCompletion, "zstd"}, {"/raw" + bigModelCompletion, "identity"},
	} {
		status, header, got := send("POST", tc.path, testKey, body)
		if status != 200 || got != stream || header.Get("X-Token-Test") != bigModelMode ||
			header.Get("X-Bench-Codec") != tc.codec || header.Get("X-Bench-Sha256") != sha {
			t.Fatal("GLM relay body or metrics incorrect", tc.path, status)
		}
	}
	if status, _, _ := send("POST", bigModelCompletion, "wrong", body); status != 401 {
		t.Fatal("wrong transport key", status)
	}
	if status, _, _ := send("POST", bigModelCompletion, testKey, []byte(`{"model":"glm-5.4","model":"other"}`)); status != 400 {
		t.Fatal("ambiguous model allowed", status)
	}
	if err := adapter.Close(); err != nil {
		t.Fatal(err)
	}
	if status, _, _ := send("GET", bigModelModels, testKey, nil); status != 503 {
		t.Fatal("unavailable private relay", status)
	}
	if requests.Load() != 2 {
		t.Fatal("unexpected model call count", requests.Load())
	}
}
