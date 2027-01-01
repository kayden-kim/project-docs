package example

import io.kotest.common.ExperimentalKotest
import io.kotest.property.Arb
import io.kotest.property.PropTestConfig
import io.kotest.property.arbitrary.int
import io.kotest.property.arbitrary.list
import io.kotest.property.checkAll
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestInfo

private const val KEYS = 4
private const val LIMIT = 4
private const val CASES = 1000

// The same pinned versions and seed generate and shrink the same sequences.
private const val SEED = 20270101L

class LedgerTest {
    private lateinit var test: TestInfo

    // Injected here: a parameter on the test method would change its name in the report.
    @BeforeEach
    fun identify(info: TestInfo) {
        test = info
    }

    @Test
    @OptIn(ExperimentalKotest::class) // PropTestConfig has experimental default arguments.
    fun acceptsEachKeyOnce() {
        val meter = Meter(test, LIMIT)
        var counterexample: String? = null
        // Kotest turns every throwable into an assertion failure, but a crash is no verdict: rethrow it as it was.
        var crash: Throwable? = null
        val run = runCatching {
            runBlocking {
                val sequences = Arb.list(Arb.int(0 until KEYS), 1..LIMIT)
                checkAll(PropTestConfig(seed = SEED, iterations = CASES), sequences) { keys ->
                    if (crash != null) return@checkAll
                    val failing = try {
                        judge(meter, keys)
                    } catch (e: Throwable) {
                        // While a violation shrinks, a candidate that crashes is not a smaller violation.
                        if (counterexample != null) return@checkAll
                        crash = e
                        throw e
                    }
                    if (failing != null) {
                        // The last failing call is the sequence that Kotest reduced to.
                        counterexample = "keys=$failing seed=$SEED"
                        throw AssertionError(counterexample)
                    }
                }
            }
        }
        crash?.let { throw it }
        meter.write(counterexample)
        run.getOrThrow()
    }

    /** Judges one sequence and returns the executed keys if the last answer breaks the contract. */
    private fun judge(meter: Meter, keys: List<Int>): List<Int>? {
        meter.start()
        val ledger = Ledger()
        meter.prepared()
        var steps = 0
        var duplicate = false
        var retry = false
        var agrees = true
        while (agrees && steps < keys.size) {
            val key = keys[steps]
            val first = keys.indexOf(key) == steps
            duplicate = duplicate || !first
            retry = retry || steps > 0 && keys[steps - 1] == key
            agrees = ledger.accept(key) == first
            steps++
        }
        meter.judged(agrees, steps, mapOf("duplicate" to duplicate, "retry" to retry))
        return if (agrees) null else keys.subList(0, steps)
    }
}
