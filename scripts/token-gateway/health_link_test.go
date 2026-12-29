package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestHealthQueueIsolation(t *testing.T) {
	edgeID, originID := identity(t, "relay-edge.internal"), identity(t, controlHost)
	roots := x509.NewCertPool()
	roots.AddCert(edgeID.Leaf)
	roots.AddCert(originID.Leaf)
	var edge, origin counters
	started, release := make(chan struct{}), make(chan struct{})
	var secondary atomic.Int32
	listener := func(probes bool) *httptest.Server {
		s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Host == controlHost {
				origin.gate.serveSync(w, r)
				return
			}
			if probes {
				secondary.Add(1)
				if !healthRequest(r) {
					t.Error("unexpected traffic on secondary transport")
				}
				w.WriteHeader(204)
				return
			}
			if r.URL.Path == "/upload" {
				close(started)
				<-release
				io.Copy(io.Discard, r.Body)
			}
			w.WriteHeader(200)
		}))
		s.TLS = originTLS(roots)
		s.TLS.Certificates = []tls.Certificate{originID}
		s.StartTLS()
		t.Cleanup(s.Close)
		return s
	}
	primary, backup := listener(false), listener(true)
	addr := primary.Listener.Addr().String()
	cfg := clientTLS(true, site, roots, edgeID)
	main := linkTransport(addr, backup.Listener.Addr().String(), cfg)
	main.MaxConnsPerHost = 1
	defer main.CloseIdleConnections()
	other := linkTransport(backup.Listener.Addr().String(), "", cfg.Clone())
	defer other.CloseIdleConnections()
	h := relay(site, addr, true, &healthLink{normal: main, separate: other, stats: &edge}, &edge)
	send := func(method, path, body, header string) int {
		ctx, cancel := context.WithTimeout(t.Context(), 2*time.Second)
		defer cancel()
		req := httptest.NewRequestWithContext(ctx, method, path, strings.NewReader(body))
		req.Host = site
		if header != "" {
			req.Header.Set(header, "fixture")
			if header == "User-Agent" {
				req.Header.Set(header, strings.Repeat("x", 1025))
			}
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w.Code
	}
	if send("GET", "/health", "", "") != 200 {
		t.Fatal("primary not checked before sync")
	}
	edge.gate.syncOnce(main)
	for _, v := range [][4]string{
		{"GET", "/health?detail=1", "", ""}, {"GET", "/health", "body", ""},
		{"GET", "/health", "", "User-Agent"}, {"POST", "/health", "", ""},
		{"GET", "/health", "", "X-Api-Key"}, {"GET", "/health", "", "Cookie"},
	} {
		if send(v[0], v[1], v[2], v[3]) != 200 {
			t.Fatal("non-probe left the normal transport")
		}
	}
	done := make(chan int, 1)
	go func() { done <- send("POST", "/upload", "pending", "") }()
	select {
	case <-started:
	case <-time.After(time.Second):
		close(release)
		t.Fatal("upload did not start")
	}
	status := send("GET", "/health", "", "")
	close(release)
	if <-done != 200 || status != 204 || secondary.Load() != 1 {
		t.Fatal("health check shared the blocked upload queue")
	}
	edge.gate.mu.Lock()
	edge.gate.lastSync = time.Now().Add(-time.Minute)
	edge.gate.mu.Unlock()
	if send("GET", "/health", "", "") != 200 {
		t.Fatal("stale sync masked primary path")
	}
}

type failingPath struct {
	err   error
	calls int
}

func (f *failingPath) RoundTrip(r *http.Request) (*http.Response, error) {
	f.calls++
	return nil, f.err
}

func TestFailedProbeDoesNotReplay(t *testing.T) {
	var stats counters
	stats.gate.lastSync = time.Now()
	main := &failingPath{err: context.Canceled}
	other := &failingPath{err: errors.New("fixture link unavailable")}
	h := relay(site, "origin.invalid", true, &healthLink{normal: main, separate: other, stats: &stats}, &stats)
	for i, path := range []string{"/health", "/health", "/business"} {
		r := httptest.NewRequest("GET", path, nil)
		r.Host = site
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != 502 || other.calls != 1 || main.calls != i {
			t.Fatal("unexpected replay or missing cooldown")
		}
	}
	w := httptest.NewRecorder()
	stats.links.report(w, nil)
	var v map[string]uint64
	if json.Unmarshal(w.Body.Bytes(), &v) != nil || v["healthRequests"] != 2 || v["isolated"] != 1 ||
		v["healthFailures"] != 2 || v["healthCanceled"] != 1 || v["businessFailures"] != 1 ||
		v["businessCanceled"] != 1 || stats.failures.Load() != 3 {
		t.Fatal("link failure categories did not reconcile")
	}
}
