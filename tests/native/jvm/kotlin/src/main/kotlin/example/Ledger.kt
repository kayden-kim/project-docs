package example

/** Accept each request key once. */
class Ledger {
    private val keys = mutableSetOf<Int>()

    fun accept(key: Int): Boolean = keys.add(key)
}
