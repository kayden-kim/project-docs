package example;

/** Pays each order once; the Ledger of the core module tells which request is the first. */
public final class Refunds {
    private final Ledger orders = new Ledger();
    private int total;

    /** Pays amount unless order was already paid, and returns the total paid. */
    public int refund(int order, int amount) {
        if (orders.accept(order)) {
            total += amount;
        }
        return total;
    }
}
