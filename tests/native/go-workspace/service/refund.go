// Package service is example product code that depends on another module of the workspace.
package service

import "example/ledger"

// Refunds pays each order once.
type Refunds struct {
	orders *ledger.Ledger
	total  int
}

// NewRefunds returns a service that has paid nothing.
func NewRefunds() *Refunds {
	return &Refunds{orders: ledger.New()}
}

// Refund pays amount unless order was already paid, and returns the total paid.
func (r *Refunds) Refund(order, amount int) int {
	if r.orders.Accept(order) {
		r.total += amount
	}
	return r.total
}
