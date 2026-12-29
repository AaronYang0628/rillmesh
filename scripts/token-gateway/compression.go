package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/klauspost/compress/zstd"
)

const (
	betterMin    = 256 << 10
	betterSlots  = 2
	maxSampleAge = 5 * time.Second
)

type strategy string

const (
	standard strategy = "default"
	control  strategy = "control"
	better   strategy = "better"
	pressure strategy = "pressure"
	busy     strategy = "busy"
)

func (s strategy) level() zstd.EncoderLevel {
	if s == better {
		return zstd.SpeedBetterCompression
	}
	return zstd.SpeedDefault
}

type resources struct {
	at     time.Time
	cpu    int
	memory int
}

func (r *resources) available(now time.Time) bool {
	return r != nil && !now.Before(r.at) && now.Sub(r.at) <= maxSampleAge &&
		r.cpu < 60 && r.memory < 60
}

type ticks struct {
	total, idle uint64
}

func cpuTicks() ticks {
	f, err := os.Open("/proc/stat")
	if err != nil {
		return ticks{}
	}
	defer f.Close()
	var user, nice, system, idle, wait, irq, soft, steal uint64
	if _, err := fmt.Fscanf(f, "cpu %d %d %d %d %d %d %d %d", &user, &nice, &system, &idle, &wait, &irq, &soft, &steal); err != nil {
		return ticks{}
	}
	return ticks{user + nice + system + idle + wait + irq + soft + steal, idle}
}

// Linux production services use cgroup v2. Unknown limits, old samples and
// unsupported hosts must leave the ordinary Default path usable.
func sampleResources(prev, next ticks, at time.Time) *resources {
	if prev.total == 0 || next.total <= prev.total || next.idle < prev.idle || next.idle-prev.idle > next.total-prev.total {
		return nil
	}
	raw, err := os.ReadFile("/proc/self/cgroup")
	group, ok := strings.CutPrefix(strings.TrimSpace(string(raw)), "0::/")
	if err != nil || !ok || strings.Contains(group, "..") {
		return nil
	}
	dir := filepath.Join("/sys/fs/cgroup", group)
	if group == "system.slice/token-p47-edge.service" {
		// 47 does not allow /sys traversal. The unit privately bind-mounts
		// only its two live counters read-only. Never assume missing = idle.
		dir = "/run/rillmesh-p47"
	}
	memory := func(name string) uint64 {
		b, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			return 0
		}
		n, _ := strconv.ParseUint(strings.TrimSpace(string(b)), 10, 64)
		return n
	}
	used, limit := memory("memory.current"), memory("memory.max")
	if used == 0 || limit == 0 || used >= limit {
		return nil
	}
	return &resources{at, int(100 - 100*(next.idle-prev.idle)/(next.total-prev.total)), int(100 * used / limit)}
}

type compression struct {
	canary  bool
	started int64
	sample  atomic.Pointer[resources]
	active  atomic.Int32
	mu      sync.Mutex
	days    []dailyCompression
}

func (c *compression) start(ctx context.Context, canary bool, started int64) {
	c.canary, c.started = canary, started
	go func() {
		ticker := time.NewTicker(2 * time.Second)
		defer ticker.Stop()
		prev := cpuTicks()
		for {
			select {
			case <-ctx.Done():
				return
			case at := <-ticker.C:
				next := cpuTicks()
				c.sample.Store(sampleResources(prev, next, at))
				prev = next
			}
		}
	}()
	go func() {
		ticker := time.NewTicker(5 * time.Minute)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				c.checkpoint()
			}
		}
	}()
}

// Check the same resource gates for both randomized arms.
// Never wait for a slot, or change the codec after an upload has started.
func (c *compression) choose(size int64, preferBetter bool) strategy {
	if !c.canary || size < betterMin {
		return standard
	}
	if !c.sample.Load().available(time.Now()) {
		return pressure
	}
	if c.active.Add(1) > betterSlots {
		c.active.Add(-1)
		return busy
	}
	if !preferBetter {
		c.active.Add(-1)
		return control
	}
	return better
}

// Disjoint upper bounds, with one final overflow bin. Encoder time excludes
// input reads and blocked pipe writes; it is not CPU time or client latency.
var sizeKB = [...]int{64, 128, 256, 512, 1024, 2048, 4096}
var workMS = [...]int{1, 2, 5, 10, 20, 50, 100, 250, 500}

type compressionGroup struct {
	Paired        uint64                  `json:"paired"`
	PairedDefault uint64                  `json:"pairedDefault"`
	PairedBetter  uint64                  `json:"pairedBetter"`
	PairedWins    uint64                  `json:"pairedWins"`
	Completed     uint64                  `json:"completed"`
	Aborted       uint64                  `json:"aborted"`
	Plain         uint64                  `json:"plain"`
	Wire          uint64                  `json:"wire"`
	WorkUS        uint64                  `json:"workUS"`
	Work          [len(workMS) + 1]uint64 `json:"work"`
	Sizes         [len(sizeKB) + 1]uint64 `json:"sizes"`
	SizePlain     [len(sizeKB) + 1]uint64 `json:"sizePlain"`
	SizeWire      [len(sizeKB) + 1]uint64 `json:"sizeWire"`
}

type dailyCompression struct {
	Day    string                        `json:"day"`
	Groups map[strategy]compressionGroup `json:"groups"`
}

var beijing = time.FixedZone("CST", 8*3600)

func (c *compression) record(plan strategy, size int64, wire uint64, work time.Duration, err error, reference *uint64) {
	c.mu.Lock()
	defer c.mu.Unlock()
	day := time.Now().In(beijing).Format(time.DateOnly)
	if len(c.days) == 0 || c.days[len(c.days)-1].Day != day {
		c.days = append(c.days, dailyCompression{day, make(map[strategy]compressionGroup)})
		if len(c.days) > 14 {
			c.days = c.days[1:]
		}
	}
	groups := c.days[len(c.days)-1].Groups
	g := groups[plan]
	if err != nil {
		g.Aborted++
	} else {
		g.Completed++
		if reference != nil {
			g.Paired++
			g.PairedDefault += *reference
			g.PairedBetter += wire
			if wire < *reference {
				g.PairedWins++
			}
		}
		g.Plain += uint64(size)
		g.Wire += wire
		g.WorkUS += uint64(max(0, work.Microseconds()))
		i := 0
		for i < len(sizeKB) && size > int64(sizeKB[i])<<10 {
			i++
		}
		g.Sizes[i]++
		g.SizePlain[i] += uint64(size)
		g.SizeWire[i] += wire
		i = 0
		for i < len(workMS) && work > time.Duration(workMS[i])*time.Millisecond {
			i++
		}
		g.Work[i]++
	}
	groups[plan] = g
}

// Independent of /metrics: deployed collectors validate its fields strictly.
func (c *compression) report(w http.ResponseWriter, _ *http.Request) {
	now := time.Now()
	s := c.sample.Load()
	data := map[string]any{"schema": 1, "started": c.started, "canary": c.canary, "available": c.canary && s.available(now),
		"active": c.active.Load(), "betterMin": betterMin, "slots": betterSlots, "sizeUpperKiB": sizeKB, "workUpperMS": workMS}
	if s != nil {
		data["sampleAt"], data["cpuPercent"], data["memoryPercent"] = s.at.UnixMilli(), s.cpu, s.memory
	}
	c.mu.Lock()
	data["days"] = c.days
	raw, err := json.Marshal(data)
	c.mu.Unlock()
	if err != nil {
		w.WriteHeader(500)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write(raw)
}

// Cumulative day snapshots, never request logs. Keep the previous day for
// the midnight boundary. Deduplicate by (started, day) across restarts.
func (c *compression) checkpoint() {
	c.mu.Lock()
	var lines [][]byte
	for _, d := range c.days[max(0, len(c.days)-2):] {
		line, err := json.Marshal(d)
		if err == nil {
			lines = append(lines, line)
		}
	}
	c.mu.Unlock()
	for _, line := range lines {
		log.Printf("compression started=%d %s", c.started, line)
	}
}
