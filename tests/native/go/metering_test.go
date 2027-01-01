// Measurement of property cases; the test owns its inputs, expectations and verdicts.
// Copy this file into each package under test and change its package name.
package ledger

import (
	"encoding/json"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"
)

// Meter counts the judged cases of one test. Make one per test and worker goroutine. Each case is Start,
// build the product state, Prepared, judge, Judged; a discarded input calls Reject. Start once the input
// is ready. A test that draws its input inside the case calls Start before it and Generated after it.
// Counting stops at the first case that fails or panics: what follows is shrinking or replay.
type Meter struct {
	t                               *testing.T
	limit, cases, rejected, longest int
	classes                         map[string]int
	setup, generation, judging      time.Duration
	split                           int // Judged cases that timed their generation apart.
	started, generated, ready       time.Time
	open, failed                    bool
}

// NewMeter measures sequences of at most limit steps for t.
func NewMeter(t *testing.T, limit int) *Meter {
	return &Meter{t: t, limit: limit, classes: map[string]int{}}
}

// Start begins building one case.
func (m *Meter) Start() {
	m.failed = m.failed || m.open // The previous case panicked before its verdict.
	m.open = true
	m.started = time.Now()
	m.generated = time.Time{}
	m.ready = m.started
}

// Generated ends the input generation of the current case; setup starts here.
func (m *Meter) Generated() {
	m.generated = time.Now()
	m.ready = m.generated
}

// Prepared ends the setup of the current case.
func (m *Meter) Prepared() { m.ready = time.Now() }

// Reject discards the current case before judgement.
func (m *Meter) Reject() {
	m.open = false
	if !m.failed {
		m.rejected++
	}
}

// Judged records a verdict after steps were executed; classes maps each label to whether the case belongs.
func (m *Meter) Judged(valid bool, steps int, classes map[string]bool) {
	judged := time.Now()
	m.open = false
	if !m.failed {
		m.cases++
		for name, hit := range classes {
			count := m.classes[name]
			if hit {
				count++
			}
			m.classes[name] = count
		}
		m.longest = max(m.longest, steps)
		begin := m.started
		if !m.generated.IsZero() {
			m.generation += m.generated.Sub(m.started)
			m.split++
			begin = m.generated
		}
		m.setup += m.ready.Sub(begin)
		m.judging += judged.Sub(m.ready)
	}
	m.failed = m.failed || !valid
}

// Write records this worker's batch for the adapter. A plain `go test` run has no FORMAL_PARTS.
func (m *Meter) Write() {
	m.t.Helper()
	dir := os.Getenv("FORMAL_PARTS")
	if dir == "" {
		return
	}
	// The import path of the package under test, also from its external _test package.
	pkg := strings.TrimSuffix(reflect.TypeFor[Meter]().PkgPath(), "_test")
	workload := map[string]any{
		"cases": m.cases, "rejected": m.rejected, "class_hits": m.classes,
		"sequence_limit": m.limit, "max_sequence": m.longest,
		"setup_ns": m.setup.Nanoseconds(), "judge_ns": m.judging.Nanoseconds(),
	}
	// An incomplete generation total is left out; setup never includes it.
	if m.cases > 0 && m.split == m.cases {
		workload["generation_ns"] = m.generation.Nanoseconds()
	}
	part := map[string]any{"test_id": pkg + "::" + m.t.Name(), "workload": workload}
	file, err := os.CreateTemp(dir, "part-*.json")
	if err != nil {
		m.t.Fatal(err)
	}
	defer file.Close()
	if err := json.NewEncoder(file).Encode(part); err != nil {
		m.t.Fatal(err)
	}
}
