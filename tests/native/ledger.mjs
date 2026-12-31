// Example product code for the fast-check property.

/** Accept each request key once. */
export class Ledger {
  #keys = new Set();

  accept(key) {
    if (this.#keys.has(key)) return false;
    this.#keys.add(key);
    return true;
  }
}
