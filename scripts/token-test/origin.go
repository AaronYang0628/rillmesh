package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"time"

	"github.com/klauspost/compress/zstd"
)

type fields = map[string]any

type originHandler struct {
	bigModel http.RoundTripper
}

func (o originHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method == "GET" && r.URL.Path == "/ready" {
		w.Header().Set("X-Token-Test", "synthetic-no-inference")
		w.WriteHeader(204)
		return
	}
	bigModel := isBigModelRoute(r.Method, r.URL.Path)
	if !bigModel && (r.Method != "POST" || !validPath(r.URL.Path)) {
		fail(w, 404, "Unknown test endpoint")
		return
	}
	expected := "X-Bench-Synthetic"
	if bigModel {
		expected = "X-Bench-GLM"
	}
	if r.Header.Get(expected) != "1" {
		fail(w, 401, "Expected an isolated test request")
		return
	}
	if bigModel {
		w.Header().Set("X-Token-Test", bigModelMode)
	}
	if r.Method == "GET" {
		o.relayBigModel(w, r, nil)
		return
	}
	wire := &io.LimitedReader{R: r.Body, N: limit + (1 << 20)}
	var src io.Reader = wire
	codec := "identity"
	switch r.Header.Get("Content-Encoding") {
	case "zstd":
		dec, err := zstd.NewReader(wire, zstd.WithDecoderConcurrency(1), zstd.WithDecoderMaxMemory(4<<20), zstd.WithDecoderMaxWindow(1<<20))
		if err != nil {
			fail(w, 400, "Decoder setup failed")
			return
		}
		defer dec.Close()
		src = dec
		codec = "zstd"
	case "", "identity":
	default:
		fail(w, 415, "Unsupported codec")
		return
	}
	data, err := io.ReadAll(io.LimitReader(src, limit+1))
	if err != nil {
		fail(w, 400, "Invalid or interrupted upload")
		return
	}
	if len(data) > limit || wire.N == 0 {
		fail(w, 413, "Payload too large")
		return
	}
	var opts struct {
		Model  string `json:"model"`
		Stream bool   `json:"stream"`
	}
	if json.Unmarshal(data, &opts) != nil || len(opts.Model) == 0 || len(opts.Model) > 128 {
		fail(w, 400, "Expected JSON with a model name")
		return
	}
	digest := fmt.Sprintf("%x", sha256.Sum256(data))
	encoded := int64(limit+(1<<20)) - wire.N
	w.Header().Set("X-Bench-Bytes", strconv.Itoa(len(data)))
	w.Header().Set("X-Bench-Wire-Bytes", strconv.FormatInt(encoded, 10))
	w.Header().Set("X-Bench-Sha256", digest)
	w.Header().Set("X-Bench-Codec", codec)
	if bigModel {
		o.relayBigModel(w, r, bytes.NewReader(data))
		return
	}
	id := strconv.FormatInt(time.Now().UnixNano(), 36)
	parts := []string{"[模拟回显，无模型推理] ", fmt.Sprintf("请求 %d B，", len(data)), fmt.Sprintf("%s 传输 %d B，", codec, encoded), fmt.Sprintf("节省 %.1f%%。", 100*(1-float64(encoded)/float64(len(data))))}
	text := parts[0] + parts[1] + parts[2] + parts[3]
	switch r.URL.Path {
	case "/v1/chat/completions":
		msg := fields{"role": "assistant", "content": text}
		if !opts.Stream {
			send(w, 200, fields{"id": "chatcmpl-" + id, "model": opts.Model, "object": "chat.completion", "created": time.Now().Unix(), "choices": []fields{{"index": 0, "message": msg, "finish_reason": "stop"}}})
			return
		}
		stream(w, r, parts, func(event string, v any, i int) bool {
			delta := fields{}
			var finish any
			switch event {
			case "start":
				delta["role"] = "assistant"
			case "data":
				delta["content"] = v
			case "end":
				finish = "stop"
			}
			ok := sse(w, "", fields{"id": "chatcmpl-" + id, "object": "chat.completion.chunk", "created": time.Now().Unix(), "model": opts.Model, "choices": []fields{{"index": 0, "delta": delta, "finish_reason": finish}}})
			if ok && event == "end" {
				_, err := fmt.Fprint(w, "data: [DONE]\n\n")
				return err == nil
			}
			return ok
		})
	case "/v1/messages":
		msg := fields{"id": "msg_" + id, "role": "assistant", "model": opts.Model, "type": "message", "content": []fields{}, "stop_reason": nil, "stop_sequence": nil, "usage": fields{"input_tokens": 0, "output_tokens": 0}}
		if !opts.Stream {
			msg["content"] = []fields{{"type": "text", "text": text}}
			msg["stop_reason"] = "end_turn"
			send(w, 200, msg)
			return
		}
		stream(w, r, parts, func(event string, v any, i int) bool {
			switch event {
			case "start":
				return sse(w, "message_start", fields{"message": msg}) && sse(w, "content_block_start", fields{"index": 0, "content_block": fields{"type": "text", "text": ""}})
			case "data":
				return sse(w, "content_block_delta", fields{"index": 0, "delta": fields{"type": "text_delta", "text": v}})
			}
			return sse(w, "content_block_stop", fields{"index": 0}) && sse(w, "message_delta", fields{"delta": fields{"stop_reason": "end_turn", "stop_sequence": nil}, "usage": fields{"output_tokens": 0}}) && sse(w, "message_stop", fields{})
		})
	case "/v1/responses":
		part := fields{"type": "output_text", "text": text, "annotations": []string{}}
		item := fields{"id": "msg_" + id, "type": "message", "status": "completed", "role": "assistant", "content": []fields{part}}
		resp := fields{"id": "resp_" + id, "object": "response", "created_at": time.Now().Unix(), "status": "completed", "model": opts.Model, "output": []fields{item}, "error": nil}
		if !opts.Stream {
			send(w, 200, resp)
			return
		}
		seq := 0
		emit := func(name string, obj fields) bool { obj["sequence_number"] = seq; seq++; return sse(w, name, obj) }
		stream(w, r, parts, func(event string, v any, i int) bool {
			common := fields{"item_id": item["id"], "output_index": 0, "content_index": 0}
			switch event {
			case "start":
				initial := fields{"id": resp["id"], "object": "response", "status": "in_progress", "model": opts.Model, "created_at": resp["created_at"], "output": []fields{}}
				return emit("response.created", fields{"response": initial}) && emit("response.output_item.added", fields{"output_index": 0, "item": fields{"id": item["id"], "type": "message", "role": "assistant", "status": "in_progress", "content": []fields{}}}) && emit("response.content_part.added", fields{"output_index": 0, "item_id": item["id"], "content_index": 0, "part": fields{"type": "output_text", "text": "", "annotations": []string{}}})
			case "data":
				common["delta"] = v
				return emit("response.output_text.delta", common)
			}
			common["text"] = text
			return emit("response.output_text.done", common) && emit("response.content_part.done", fields{"output_index": 0, "item_id": item["id"], "content_index": 0, "part": part}) && emit("response.output_item.done", fields{"output_index": 0, "item": item}) && emit("response.completed", fields{"response": resp})
		})
	}
}

func (o originHandler) relayBigModel(w http.ResponseWriter, r *http.Request, body io.Reader) {
	req, err := http.NewRequestWithContext(r.Context(), r.Method, "http://bigmodel"+r.URL.Path, body)
	if err != nil {
		fail(w, 500, "Test relay setup failed")
		return
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := o.bigModel.RoundTrip(req)
	if err != nil {
		fail(w, 503, "The temporary BigModel test relay is unavailable or expired")
		return
	}
	relayResponse(w, resp)
}

func sse(w http.ResponseWriter, event string, obj fields) bool {
	if event != "" {
		obj["type"] = event
		fmt.Fprintf(w, "event: %s\n", event)
	}
	b, err := json.Marshal(obj)
	if err != nil {
		return false
	}
	if _, err = fmt.Fprintf(w, "data: %s\n\n", b); err != nil {
		return false
	}
	return http.NewResponseController(w).Flush() == nil
}

func stream(w http.ResponseWriter, r *http.Request, parts []string, emit func(string, any, int) bool) {
	w.Header().Set("Content-Type", "text/event-stream")
	if !emit("start", nil, 0) {
		return
	}
	for i, part := range parts {
		select {
		case <-r.Context().Done():
			return
		case <-time.After(100 * time.Millisecond):
		}
		if !emit("data", part, i) {
			return
		}
	}
	emit("end", nil, len(parts))
}
