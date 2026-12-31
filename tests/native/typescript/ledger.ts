export class Ledger {
  private readonly recorded = new Set<number>();

  accept(key: number): boolean {
    if (this.recorded.has(key)) return false;
    this.recorded.add(key);
    return true;
  }
}
