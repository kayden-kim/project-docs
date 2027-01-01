// Property over the service module; it fails when the ledger module it imports breaks its rule.
// Run at the workspace root with `python scripts/formal_native.py go -- go test work`.
package service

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

// Defaults for rapid's flags: a fixed seed that the command line can override, and no fail files.
func init() {
	if err := errors.Join(
		flag.Set("rapid.seed", strconv.Itoa(seed)),
		flag.Set("rapid.checks", strconv.Itoa(runs)),
		flag.Set("rapid.nofailfile", "true"),
	); err != nil {
		panic(err)
	}
}

// judge refunds one sequence of orders and stops at the first total that its own prefix disagrees with.
func judge(refunds *Refunds, orders []int) (steps int, duplicate, retry, valid bool) {
	total := 0
	for i, order := range orders {
		if slices.Contains(orders[:i], order) {
			duplicate = true
		} else {
			total += order + 1
		}
		retry = retry || i > 0 && orders[i-1] == order
		if refunds.Refund(order, order+1) != total {
			return i + 1, duplicate, retry, false
		}
	}
	return len(orders), duplicate, retry, true
}

func TestRefundsEachOrderOnce(t *testing.T) {
	meter := NewMeter(t, limit)
	var violation string // The latest one: rapid ends a failure by replaying the reduced input.
	defer func() {
		meter.Write()
		if violation != "" {
			t.Attr("formal.violation", violation)
		}
	}()
	sequences := rapid.SliceOfN(rapid.IntRange(0, 3), 1, limit)
	rapid.Check(t, func(r *rapid.T) {
		meter.Start()
		orders := sequences.Draw(r, "orders")
		meter.Generated()
		refunds := NewRefunds()
		meter.Prepared()
		steps, duplicate, retry, valid := judge(refunds, orders)
		meter.Judged(valid, steps, map[string]bool{"duplicate": duplicate, "retry": retry})
		if !valid {
			violation = fmt.Sprintf("seed=%s minimal=%v", flag.Lookup("rapid.seed").Value, orders)
			r.Fatalf("total disagrees with the paid prefix: %v", orders)
		}
	})
}
