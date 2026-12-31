// Package ledger is example product code for the property test.
package ledger

// Ledger accepts each request key once.
type Ledger struct{ keys map[int]bool }

// New returns an empty ledger.
func New() *Ledger {
	return &Ledger{keys: map[int]bool{}}
}

// Accept reports whether key is new and remembers it.
func (l *Ledger) Accept(key int) bool {
	if l.keys[key] {
		return false
	}
	l.keys[key] = true
	return true
}
