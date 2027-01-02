package discount

import (
	"testing"

	"pgregory.net/rapid"
)

// A tenth of the price. The contract caps it at 50, and the table of discount levels has an entry for each.
func discount(price int) int { return price / 10 }

var levels [51]int

func TestPasses(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		if price := rapid.IntRange(0, 999).Draw(t, "price"); discount(price) > price {
			t.Fatalf("discount %d exceeds the price", discount(price))
		}
	})
}

func TestViolated(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		if price := rapid.IntRange(0, 999).Draw(t, "price"); discount(price) > 50 {
			t.Fatalf("discount %d exceeds 50", discount(price))
		}
	})
}

func TestCrashes(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		levels[discount(rapid.IntRange(0, 999).Draw(t, "price"))]++
	})
}

func TestStarved(t *testing.T) {
	rapid.Check(t, func(t *rapid.T) {
		if rapid.IntRange(0, 999).Draw(t, "price") <= 999 {
			t.Skip("no such price")
		}
	})
}
