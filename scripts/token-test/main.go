// Isolated upload test: client HTTPS -> streaming Zstd -> origin-host.
package main

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"github.com/klauspost/compress/zstd"
	"golang.org/x/crypto/acme/autocert"
)

const (
	site    = "token-test.gateway.invalid"
	wgAddr  = "10.223.0.1:19731"
	sshAddr = "127.0.0.1:19731"
	limit   = 16 << 20
)

func send(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func fail(w http.ResponseWriter, code int, msg string) {
	send(w, code, map[string]any{"error": map[string]string{"type": "test_gateway", "message": msg}})
}

func server(addr string, h http.Handler) *http.Server {
	return &http.Server{Addr: addr, Handler: h, ReadHeaderTimeout: 8 * time.Second,
		ReadTimeout: 180 * time.Second, WriteTimeout: 200 * time.Second, IdleTimeout: 60 * time.Second,
		MaxHeaderBytes: 32 << 10, ErrorLog: log.New(io.Discard, "", 0)}
}

func capacity(n int, next http.Handler) http.HandlerFunc {
	slots := make(chan struct{}, n)
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Token-Test", "synthetic-no-inference")
		select {
		case slots <- struct{}{}:
			defer func() { <-slots }()
			next.ServeHTTP(w, r)
		default:
			fail(w, 429, "Test service busy")
		}
	}
}

func validPath(path string) bool {
	switch path {
	case "/v1/chat/completions", "/v1/responses", "/v1/messages":
		return true
	}
	return false
}

// Select a healthy path before starting a request. Never replay partial uploads.
type edge struct {
	key    [sha256.Size]byte
	client *http.Transport
	target atomic.Value
}

func newEdge(key [sha256.Size]byte) *edge {
	e := &edge{key: key, client: &http.Transport{DisableCompression: true, MaxIdleConnsPerHost: 4,
		// The loopback SSH forward can accept the body before the 3 Mbps
		// link has drained it. 16 MiB takes ~45 seconds on an idle link.
		IdleConnTimeout: 45 * time.Second, ResponseHeaderTimeout: 150 * time.Second,
		DialContext: (&net.Dialer{Timeout: 3 * time.Second}).DialContext}}
	e.target.Store("")
	return e
}

func (e *edge) check() {
	misses := 0
	for {
		chosen := ""
		active := e.target.Load().(string)
		for _, addr := range []string{wgAddr, sshAddr} {
			timeout := 1500 * time.Millisecond
			if addr == active || addr == sshAddr {
				timeout = 8 * time.Second
			}
			ctx, cancel := context.WithTimeout(context.Background(), timeout)
			req, _ := http.NewRequestWithContext(ctx, "GET", "http://"+addr+"/ready", nil)
			resp, err := e.client.RoundTrip(req)
			if err == nil {
				if resp.StatusCode == 204 && resp.Header.Get("X-Token-Test") == "synthetic-no-inference" {
					chosen = addr
				}
				resp.Body.Close()
			}
			cancel()
			if chosen != "" {
				break
			}
		}
		// Health probes share the small return link with large uploads.
		// A single late probe must not take a working path out of service.
		if chosen == "" && active != "" {
			misses++
			if misses < 3 {
				time.Sleep(2 * time.Second)
				continue
			}
		}
		misses = 0
		if old := e.target.Swap(chosen); old != chosen {
			log.Printf("test transport: %s", link(chosen))
		}
		time.Sleep(15 * time.Second)
	}
}

func link(target string) string {
	switch target {
	case wgAddr:
		return "wireguard"
	case sshAddr:
		return "ssh"
	}
	return "offline"
}

func (e *edge) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if !strings.EqualFold(strings.TrimSuffix(r.Host, ":443"), site) {
		fail(w, 421, "Wrong host")
		return
	}
	target := e.target.Load().(string)
	if r.Method == "GET" && r.URL.Path == "/" {
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		fmt.Fprintln(w, "独立传输测试\n模拟回显: /v1 和 /raw/v1，模型 bench-auto\n智谱短测（需要已启用临时凭据）: /glm/v1 和 /raw/glm/v1，模型 glm-5.4\n客户端请使用独立传输测试 Key。")
		return
	}
	if r.Method == "GET" && r.URL.Path == "/healthz" {
		code := 200
		if target == "" {
			code = 503
		}
		send(w, code, map[string]string{"mode": "synthetic", "transport": link(target)})
		return
	}
	key := r.Header.Get("X-API-Key")
	if a := r.Header.Get("Authorization"); strings.HasPrefix(a, "Bearer ") {
		key = strings.TrimPrefix(a, "Bearer ")
	}
	digest := sha256.Sum256([]byte(key))
	if subtle.ConstantTimeCompare(digest[:], e.key[:]) != 1 {
		fail(w, 401, "Use the dedicated transport-test key")
		return
	}
	path := r.URL.Path
	raw := strings.HasPrefix(path, "/raw/")
	if raw {
		path = strings.TrimPrefix(path, "/raw")
	}
	if r.Method == "GET" && path == "/v1/models" {
		var models []map[string]any
		for _, name := range []string{"bench-auto", "bench-code", "bench-mixed"} {
			models = append(models, map[string]any{"id": name, "object": "model", "created": 0, "owned_by": "synthetic-test"})
		}
		send(w, 200, map[string]any{"object": "list", "data": models})
		return
	}
	bigModel := isBigModelRoute(r.Method, path)
	if !bigModel && (r.Method != "POST" || !validPath(path)) {
		fail(w, 404, "Unknown test endpoint")
		return
	}
	if target == "" {
		fail(w, 503, "Test link not ready")
		return
	}
	if r.ContentLength > limit {
		fail(w, 413, "16 MiB maximum")
		return
	}
	if s := r.Header.Get("Content-Encoding"); s != "" && s != "identity" {
		fail(w, 415, "Send an uncompressed JSON body")
		return
	}
	raw = raw || r.Header.Get("X-Bench-Compression") == "off"
	var body io.Reader
	if r.Method == "POST" {
		r.Body = http.MaxBytesReader(w, r.Body, limit)
		reader, writer := io.Pipe()
		defer reader.Close()
		body = reader
		go func() {
			_ = writer.CloseWithError(upload(writer, r.Body, raw))
		}()
	}
	req, err := http.NewRequestWithContext(r.Context(), r.Method, "http://"+target+path, body)
	if err != nil {
		fail(w, 500, "Request setup failed")
		return
	}
	// Construct a fresh request; no client keys, cookies, query or arbitrary headers leave the edge.
	req.Header.Set("Content-Type", "application/json")
	if bigModel {
		req.Header.Set("X-Bench-GLM", "1")
	} else {
		req.Header.Set("X-Bench-Synthetic", "1")
	}
	if body != nil && !raw {
		req.Header.Set("Content-Encoding", "zstd")
	}
	resp, err := e.client.RoundTrip(req)
	if err != nil {
		var tooBig *http.MaxBytesError
		var netErr net.Error
		if errors.As(err, &tooBig) {
			fail(w, 413, "16 MiB maximum")
		} else if errors.As(err, &netErr) && netErr.Timeout() {
			log.Printf("test link timeout (%s)", link(target))
			fail(w, 504, "Test link timed out")
		} else {
			if r.Context().Err() == nil {
				log.Printf("test link error (%s, %T)", link(target), err)
			}
			fail(w, 502, "Test link failed")
		}
		return
	}
	for _, k := range []string{"X-Token-Test", "X-Bench-Bytes", "X-Bench-Wire-Bytes", "X-Bench-Sha256", "X-Bench-Codec"} {
		if v := resp.Header.Get(k); v != "" {
			w.Header().Set(k, v)
		}
	}
	w.Header().Set("X-Bench-Transport", link(target))
	relayResponse(w, resp)
}

// Flush every received chunk and cancel the enclosing request on client exit.
func relayResponse(w http.ResponseWriter, resp *http.Response) {
	defer resp.Body.Close()
	if ct := resp.Header.Get("Content-Type"); ct != "" {
		w.Header().Set("Content-Type", ct)
	}
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(resp.StatusCode)
	buf := make([]byte, 16384)
	for {
		n, err := resp.Body.Read(buf)
		if n > 0 {
			if _, werr := w.Write(buf[:n]); werr != nil {
				return
			}
			if http.NewResponseController(w).Flush() != nil {
				return
			}
		}
		if err != nil {
			return
		}
	}
}

func upload(dst io.Writer, src io.Reader, raw bool) error {
	if raw {
		_, err := io.Copy(dst, src)
		return err
	}
	z, err := zstd.NewWriter(dst, zstd.WithEncoderLevel(zstd.EncoderLevelFromZstd(3)), zstd.WithEncoderConcurrency(1), zstd.WithWindowSize(1<<20))
	if err != nil {
		return err
	}
	buf := make([]byte, 64<<10)
	for {
		n, err := io.ReadFull(src, buf)
		if n > 0 {
			if _, e := z.Write(buf[:n]); e != nil {
				return e
			}
		}
		if err == io.EOF || err == io.ErrUnexpectedEOF {
			return z.Close()
		}
		if err != nil {
			return err
		}
		if err = z.Flush(); err != nil {
			return err
		}
	}
}

func runEdge() {
	b, err := os.ReadFile(filepath.Join(os.Getenv("CREDENTIALS_DIRECTORY"), "access"))
	digest, parseErr := hex.DecodeString(strings.TrimSpace(string(b)))
	if err != nil || parseErr != nil || len(digest) != sha256.Size {
		log.Fatal("Missing test credential")
	}
	e := newEdge([sha256.Size]byte(digest))
	go e.check()
	h := capacity(8, e)
	m := &autocert.Manager{Prompt: autocert.AcceptTOS, Cache: autocert.DirCache(filepath.Join(os.Getenv("STATE_DIRECTORY"), "certs")), HostPolicy: autocert.HostWhitelist(site)}
	go func() { log.Fatal(server(":80", m.HTTPHandler(http.NotFoundHandler())).ListenAndServe()) }()
	// This listener is loopback-only and is reached via the private test SSH
	// connection. The public listener still requires the configured hostname.
	local := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host, _, _ := net.SplitHostPort(r.Host)
		if host == "127.0.0.1" || host == "localhost" {
			r.Host = site
		}
		h.ServeHTTP(w, r)
	})
	go func() { log.Fatal(server("127.0.0.1:19732", local).ListenAndServe()) }()
	s := server(":443", h)
	s.TLSConfig = m.TLSConfig()
	s.TLSConfig.MinVersion = tls.VersionTLS12
	log.Fatal(s.ListenAndServeTLS("", ""))
}

func main() {
	if len(os.Args) != 2 {
		log.Fatal("expected edge, origin or bigmodel")
	}
	switch os.Args[1] {
	case "edge":
		runEdge()
	case "origin":
		h := capacity(8, originHandler{bigModel: bigModelLink(bigModelSocket)})
		sock := "/run/token-test-origin/return.sock"
		if err := os.Remove(sock); err != nil && !os.IsNotExist(err) {
			log.Fatal(err)
		}
		l, err := net.Listen("unix", sock)
		if err != nil {
			log.Fatal(err)
		}
		go func() { log.Fatal(server("", h).Serve(l)) }()
		log.Fatal(server("10.223.0.1:19731", h).ListenAndServe())
	case "bigmodel":
		runBigModel()
	default:
		log.Fatal("unknown mode")
	}
}
