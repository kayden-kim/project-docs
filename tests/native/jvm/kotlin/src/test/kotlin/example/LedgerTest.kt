package example

import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestInfo

private const val KEYS = 4
private const val LIMIT = 4

/** Judges every key sequence up to LIMIT, shortest first: the first counterexample is a shortest one. */
class LedgerTest {
    private lateinit var test: TestInfo

    // Injected here: a parameter on the test method would change its name in the report.
    @BeforeEach
    fun identify(info: TestInfo) {
        test = info
    }

    @Test
    fun acceptsEachKeyOnce() {
        val meter = Meter(test, LIMIT)
        var counterexample: String? = null
        var count = 1
        search@ for (length in 1..LIMIT) {
            count *= KEYS
            for (number in 0 until count) {
                meter.start()
                val ledger = Ledger()
                val keys = ArrayList<Int>(length)
                var rest = number
                while (keys.size < length) {
                    keys.add(rest % KEYS)
                    rest /= KEYS
                }
                meter.prepared()
                var steps = 0
                var duplicate = false
                var retry = false
                var agrees = true
                while (agrees && steps < length) {
                    val key = keys[steps]
                    val first = keys.indexOf(key) == steps
                    duplicate = duplicate || !first
                    retry = retry || steps > 0 && keys[steps - 1] == key
                    agrees = ledger.accept(key) == first
                    steps++
                }
                meter.judged(agrees, steps, mapOf("duplicate" to duplicate, "retry" to retry))
                if (!agrees) {
                    counterexample = "keys=${keys.subList(0, steps)}"
                    break@search
                }
            }
        }
        meter.write(counterexample)
        assertNull(counterexample)
    }
}
