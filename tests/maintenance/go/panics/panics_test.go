package panics

import "testing"

func total(items []int) int { return items[0] }

func TestPanics(t *testing.T) {
	t.Run("empty", func(t *testing.T) { total(nil) })
}
