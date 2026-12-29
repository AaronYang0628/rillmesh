package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"mime"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	bigModelCompletion = "/glm/v1/chat/completions"
	bigModelModels     = "/glm/v1/models"
	bigModelSocket     = "/run/token-test-bigmodel/relay.sock"
	bigModelEndpoint   = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
	bigModelID         = "glm-5.4"
	bigModelMode       = "bigmodel-test"
)

func isBigModelRoute(method, path string) bool {
	return (method == "POST" && path == bigModelCompletion) ||
		(method == "GET" && path == bigModelModels)
}

func bigModelLink(socket string) *http.Transport {
	dialer := &net.Dialer{Timeout: 3 * time.Second}
	return &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return dialer.DialContext(ctx, "unix", socket)
		},
		DisableCompression:    true,
		MaxIdleConnsPerHost:   2,
		IdleConnTimeout:       30 * time.Second,
		ResponseHeaderTimeout: 135 * time.Second,
	}
}

type selectedBigModel bool

func (m *selectedBigModel) UnmarshalJSON(data []byte) error {
	var name string
	if *m || json.Unmarshal(data, &name) != nil || name != bigModelID {
		return errors.New("expected exactly one glm-5.4 model field")
	}
	*m = true
	return nil
}

func bigModelHandler(key string, upstream http.RoundTripper) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if !isBigModelRoute(r.Method, r.URL.Path) {
			fail(w, 404, "Unknown BigModel test endpoint")
			return
		}
		w.Header().Set("X-Token-Test", bigModelMode)
		if r.Method == "GET" {
			send(w, 200, fields{"object": "list", "data": []fields{
				{"id": bigModelID, "object": "model", "created": 0, "owned_by": "bigmodel"},
			}})
			return
		}
		data, err := io.ReadAll(io.LimitReader(r.Body, limit+1))
		if err != nil {
			fail(w, 400, "Interrupted upload")
			return
		}
		if len(data) > limit {
			fail(w, 413, "16 MiB maximum")
			return
		}
		var opts struct {
			Model selectedBigModel `json:"model"`
		}
		if json.Unmarshal(data, &opts) != nil || !opts.Model {
			fail(w, 400, "The BigModel test endpoint expects model glm-5.4")
			return
		}
		req, err := http.NewRequestWithContext(r.Context(), "POST", bigModelEndpoint, bytes.NewReader(data))
		if err != nil {
			fail(w, 500, "BigModel request setup failed")
			return
		}
		req.Header.Set("Authorization", "Bearer "+key)
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		// RoundTrip never follows redirects and the request has no
		// idempotency header. Never retry a model POST at this layer.
		resp, err := upstream.RoundTrip(req)
		if err != nil {
			fail(w, 502, "Could not reach BigModel")
			return
		}
		if resp.StatusCode < 200 || resp.StatusCode >= 300 {
			resp.Body.Close()
			status := resp.StatusCode
			if status < 400 || status > 599 {
				status = 502
			}
			fail(w, status, fmt.Sprintf("BigModel returned HTTP %d", resp.StatusCode))
			return
		}
		kind, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
		if kind != "application/json" && kind != "text/event-stream" {
			resp.Body.Close()
			fail(w, 502, "BigModel returned an unexpected content type")
			return
		}
		relayResponse(w, resp)
	}
}

func runBigModel() {
	b, err := os.ReadFile(filepath.Join(os.Getenv("CREDENTIALS_DIRECTORY"), "bigmodel-key"))
	key := strings.TrimSpace(string(b))
	if err != nil || len(key) < 16 || strings.ContainsAny(key, " \t\r\n") {
		log.Fatal("Missing or invalid BigModel test credential")
	}
	l, err := net.Listen("unix", bigModelSocket)
	if err != nil {
		log.Fatal(err)
	}
	// No proxy environment is used. The standard TLS stack verifies the
	// fixed official hostname. The decoder namespace has no egress route.
	upstream := &http.Transport{
		DialContext:           (&net.Dialer{Timeout: 6 * time.Second}).DialContext,
		ForceAttemptHTTP2:     true,
		TLSHandshakeTimeout:   10 * time.Second,
		ResponseHeaderTimeout: 120 * time.Second,
		MaxIdleConnsPerHost:   2,
		IdleConnTimeout:       30 * time.Second,
	}
	log.Fatal(server("", capacity(2, bigModelHandler(key, upstream))).Serve(l))
}
