// Property over the service module; it fails when the ledger module it imports breaks its rule.
// Run at the workspace root with `python scripts/formal_native.py go -- go test work`.
package service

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

// shrink removes single orders as long as the sequence still violates the rule.
func shrink(orders []int) []int {
	for i := range orders {
		shorter := slices.Delete(slices.Clone(orders), i, i+1)
		if _, _, _, valid := judge(NewRefunds(), shorter); !valid {
			return shrink(shorter)
		}
	}
	return orders
}

func TestRefundsEachOrderOnce(t *testing.T) {
	meter := NewMeter(t, limit)
	random := rand.New(rand.NewPCG(seed, 0))
	var failing []int
	for range runs {
		meter.Start()
		orders := make([]int, 1+random.IntN(limit))
		for i := range orders {
			orders[i] = random.IntN(4)
		}
		refunds := NewRefunds()
		meter.Prepared()
		steps, duplicate, retry, valid := judge(refunds, orders)
		meter.Judged(valid, steps, map[string]bool{"duplicate": duplicate, "retry": retry})
		if !valid {
			failing = orders
			break
		}
	}
	meter.Write()
	if failing != nil {
		minimal := fmt.Sprintf("seed=%d minimal=%v", seed, shrink(failing))
		t.Attr("formal.violation", minimal)
		t.Fatalf("total disagrees with the paid prefix: %s", minimal)
	}
}
