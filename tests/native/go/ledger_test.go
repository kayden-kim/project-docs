// Property example with pgregory.net/rapid: a repeated request key is accepted only the first time.
// Run with `python scripts/formal_native.py go -- go test ./...`.
package ledger

import (
	"errors"
	"flag"
	"fmt"
	"slices"
	"strconv"
	"testing"

	"pgregory.net/rapid"
)

const (
	seed  = 41
	runs  = 100
	limit = 8
)

// rapid reads its settings from flags. Set as defaults here, so that -rapid.seed on the command line still
// replays another seed. No fail files: a failing run must not write into the product tree.
func init() {
	if err := errors.Join(
		flag.Set("rapid.seed", strconv.Itoa(seed)),
		flag.Set("rapid.checks", strconv.Itoa(runs)),
		flag.Set("rapid.nofailfile", "true"),
	); err != nil {
		panic(err)
	}
}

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

func TestAcceptsEachKeyOnce(t *testing.T) {
	meter := NewMeter(t, limit)
	var violation string // The latest one: rapid ends a failure by replaying the reduced input.
	// rapid.Check does not return from a failure.
	defer func() {
		meter.Write()
		if violation != "" {
			// Only this attribute makes a failure a counterexample. A panic or another error does not.
			t.Attr("formal.violation", violation)
		}
	}()
	sequences := rapid.SliceOfN(rapid.IntRange(0, 3), 1, limit)
	rapid.Check(t, func(r *rapid.T) {
		meter.Start()
		keys := sequences.Draw(r, "keys")
		meter.Generated()
		ledger := New()
		meter.Prepared()
		steps, duplicate, retry, valid := judge(ledger, keys)
		meter.Judged(valid, steps, map[string]bool{"duplicate": duplicate, "retry": retry})
		if !valid {
			violation = fmt.Sprintf("seed=%s minimal=%v", flag.Lookup("rapid.seed").Value, keys)
			r.Fatalf("acceptance disagrees with the prefix: %v", keys)
		}
	})
}
