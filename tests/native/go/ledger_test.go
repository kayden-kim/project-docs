// Property example without dependencies: a repeated request key is accepted only the first time.
// Run with `python scripts/formal_native.py go -- go test ./...`.
package ledger

import (
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"os"
	"path/filepath"
	"slices"
	"testing"
	"time"
)

const (
	seed  = 41
	runs  = 100
	limit = 8
)

// judge applies one sequence and stops at the first answer that disagrees with its own prefix.
func judge(ledger *Ledger, keys []int) (steps int, duplicate, valid bool) {
	for i, key := range keys {
		first := !slices.Contains(keys[:i], key)
		duplicate = duplicate || !first
		if ledger.Accept(key) != first {
			return i + 1, duplicate, false
		}
	}
	return len(keys), duplicate, true
}

// shrink removes single keys as long as the sequence still violates the rule.
func shrink(keys []int) []int {
	for i := range keys {
		shorter := slices.Delete(slices.Clone(keys), i, i+1)
		if _, _, valid := judge(New(), shorter); !valid {
			return shrink(shorter)
		}
	}
	return keys
}

func TestAcceptsEachKeyOnce(t *testing.T) {
	random := rand.New(rand.NewPCG(seed, 0))
	var cases, duplicates, longest int
	// Summed over the judged sequences only: building the input and ledger, then judging it.
	var setup, judging time.Duration
	var failing []int
	for range runs {
		start := time.Now()
		keys := make([]int, 1+random.IntN(limit))
		for i := range keys {
			keys[i] = random.IntN(4)
		}
		ledger := New()
		prepared := time.Now()
		// Count judged sequences and only the prefix actually executed, not shrinking.
		steps, duplicate, valid := judge(ledger, keys)
		judging += time.Since(prepared)
		setup += prepared.Sub(start)
		cases++
		if duplicate {
			duplicates++
		}
		longest = max(longest, steps)
		if !valid {
			failing = keys
			break
		}
	}
	record(t, map[string]any{"workload": map[string]any{
		"cases": cases, "rejected": 0, "class_hits": map[string]int{"duplicate": duplicates},
		"sequence_limit": limit, "max_sequence": longest,
		"setup_ns": setup.Nanoseconds(), "judge_ns": judging.Nanoseconds(),
	}})
	if failing != nil {
		minimal := fmt.Sprintf("seed=%d minimal=%v", seed, shrink(failing))
		// Only this attribute makes a failure a counterexample. A panic or another error does not.
		t.Attr("formal.violation", minimal)
		t.Fatalf("acceptance disagrees with the prefix: %s", minimal)
	}
}

// record writes the judged amount for the adapter. A plain `go test` run has no FORMAL_PARTS.
func record(t *testing.T, part map[string]any) {
	dir := os.Getenv("FORMAL_PARTS")
	if dir == "" {
		return
	}
	file, err := os.OpenFile(filepath.Join(dir, "accepts-each-key-once.json"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	if err := json.NewEncoder(file).Encode(part); err != nil {
		t.Fatal(err)
	}
}
