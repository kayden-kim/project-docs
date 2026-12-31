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
// build the input and product state, Prepared, judge, Judged; a discarded input calls Reject.
// Counting stops at the first case that fails or panics: what follows is shrinking or replay.
type Meter struct {
	t                               *testing.T
	limit, cases, rejected, longest int
	classes                         map[string]int
	setup, judging                  time.Duration
	started, ready                  time.Time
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
	m.ready = m.started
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
		m.setup += m.ready.Sub(m.started)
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
	part := map[string]any{"test_id": pkg + "::" + m.t.Name(), "workload": map[string]any{
		"cases": m.cases, "rejected": m.rejected, "class_hits": m.classes,
		"sequence_limit": m.limit, "max_sequence": m.longest,
		"setup_ns": m.setup.Nanoseconds(), "judge_ns": m.judging.Nanoseconds(),
	}}
	file, err := os.CreateTemp(dir, "part-*.json")
	if err != nil {
		m.t.Fatal(err)
	}
	defer file.Close()
	if err := json.NewEncoder(file).Encode(part); err != nil {
		m.t.Fatal(err)
	}
}
