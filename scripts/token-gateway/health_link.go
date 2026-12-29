package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"sync/atomic"
	"time"
)

// Classify the health path, not a claimed client identity.
func healthRequest(r *http.Request) bool {
	return r.Method == http.MethodGet && (r.RequestURI == "" || r.RequestURI == "/health") && r.URL.RequestURI() == "/health" &&
		r.ContentLength == 0 && len(r.TransferEncoding) == 0 && r.Header.Get("Upgrade") == ""
}

// Never let a large header block or a session consume the probe lane.
func smallCheck(r *http.Request) bool {
	if !healthRequest(r) {
		return false
	}
	size := 0
	for name, values := range r.Header {
		switch http.CanonicalHeaderKey(name) {
		case "User-Agent", "Accept", "Accept-Encoding", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto":
		default:
			return false
		}
		for _, value := range values {
			size += len(name) + len(value) + 4
			if size > 1024 {
				return false
			}
		}
	}
	return true
}

type healthLink struct {
	normal, separate http.RoundTripper
	stats            *counters
}

func (h *healthLink) RoundTrip(r *http.Request) (*http.Response, error) {
	if smallCheck(r) && h.stats.links.retryAt.Load() <= time.Now().UnixMilli() {
		// Limit sync uses a clone of the normal transport. If that path
		// stops responding, make health checks exercise it directly again.
		gate := &h.stats.gate
		gate.mu.Lock()
		recent := time.Since(gate.lastSync) < 10*time.Second
		gate.mu.Unlock()
		if recent {
			h.stats.links.isolated.Add(1)
			res, err := h.separate.RoundTrip(r)
			if err != nil {
				// Only subsequent checks change paths. Never replay
				// the failed request, even if it was a health check.
				h.stats.links.retryAt.Store(time.Now().Add(30 * time.Second).UnixMilli())
			}
			return res, err
		}
	}
	return h.normal.RoundTrip(r)
}

type linkCounters struct {
	healthRequests, isolated, healthFailures, healthCanceled atomic.Uint64
	businessFailures, businessCanceled                       atomic.Uint64
	retryAt                                                  atomic.Int64
}

func (c *linkCounters) failure(r *http.Request, err error) {
	canceled := r.Context().Err() != nil || errors.Is(err, context.Canceled)
	if healthRequest(r) {
		c.healthFailures.Add(1)
		if canceled {
			c.healthCanceled.Add(1)
		}
	} else {
		c.businessFailures.Add(1)
		if canceled {
			c.businessCanceled.Add(1)
		}
	}
}

// Existing collectors strictly validate /metrics. Expose only numeric,
// process-lifetime counters on the separate loopback diagnostics endpoint.
func (c *linkCounters) report(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	json.NewEncoder(w).Encode(map[string]uint64{
		"healthRequests": c.healthRequests.Load(), "isolated": c.isolated.Load(),
		"healthFailures": c.healthFailures.Load(), "healthCanceled": c.healthCanceled.Load(),
		"businessFailures": c.businessFailures.Load(), "businessCanceled": c.businessCanceled.Load(),
	})
}
