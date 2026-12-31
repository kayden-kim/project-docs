// Property example without dependencies: a repeated request key is accepted only the first time.
// Run with `python scripts/formal_native.py go -- go test ./...`.
package ledger

import (
	"fmt"
	"math/rand/v2"
	"slices"
	"testing"
)

const (
	seed  = 41
	runs  = 100
	limit = 8
)

// judge applies one sequence and stops at the first answer that disagrees with its own prefix.
func judge(ledger *Ledger, keys []int) (steps int, duplicate, retry, valid bool) {
	for i, key := range keys {
		first := !slices.Contains(keys[:i], key)
		duplicate = duplicate || !first
		retry = retry || i > 0 && keys[i-1] == key
		if ledger.Accept(key) != first {
			return i + 1, duplicate, retry, false
		}
	}
	return len(keys), duplicate, retry, true
}

// shrink removes single keys as long as the sequence still violates the rule.
func shrink(keys []int) []int {
	for i := range keys {
		shorter := slices.Delete(slices.Clone(keys), i, i+1)
		if _, _, _, valid := judge(New(), shorter); !valid {
			return shrink(shorter)
		}
	}
	return keys
}

func TestAcceptsEachKeyOnce(t *testing.T) {
	meter := NewMeter(t, limit)
	random := rand.New(rand.NewPCG(seed, 0))
	var failing []int
	for range runs {
		meter.Start()
		keys := make([]int, 1+random.IntN(limit))
		for i := range keys {
			keys[i] = random.IntN(4)
		}
		ledger := New()
		meter.Prepared()
		steps, duplicate, retry, valid := judge(ledger, keys)
		meter.Judged(valid, steps, map[string]bool{"duplicate": duplicate, "retry": retry})
		if !valid {
			failing = keys
			break
		}
	}
	meter.Write()
	if failing != nil {
		minimal := fmt.Sprintf("seed=%d minimal=%v", seed, shrink(failing))
		// Only this attribute makes a failure a counterexample. A panic or another error does not.
		t.Attr("formal.violation", minimal)
		t.Fatalf("acceptance disagrees with the prefix: %s", minimal)
	}
}
