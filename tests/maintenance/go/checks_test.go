package checks

import (
	"errors"
	"testing"
)

func total(items []int) int { return items[0] }

func TestPasses(t *testing.T) {}

func TestAssertion(t *testing.T) {
	if got := 1 + 1; got != 3 {
		t.Errorf("got %d want 3", got)
	}
}

func TestDeclaredViolation(t *testing.T) {
	t.Attr("formal.violation", "items=[1 1]")
	t.Fatal("total is wrong")
}

func TestUnexpectedError(t *testing.T) {
	if err := errors.New("ValueError: must accept 1"); err != nil {
		t.Fatal(err)
	}
}

func TestTeardownAfterAssertion(t *testing.T) {
	t.Cleanup(func() { panic("lock is still held") })
	t.Error("got 2 want 3")
}
