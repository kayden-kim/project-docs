package example

import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardOpenOption
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

private const val KEYS = 4
private const val LIMIT = 4

/** Judges every key sequence up to LIMIT, shortest first: the first counterexample is a shortest one. */
class LedgerTest {
    @Test
    fun acceptsEachKeyOnce() {
        var cases = 0
        var duplicates = 0
        var longest = 0
        var counterexample: String? = null
        // Summed over the judged sequences only: building the input and ledger, then judging it.
        var setup = 0L
        var judging = 0L
        var count = 1
        search@ for (length in 1..LIMIT) {
            count *= KEYS
            for (number in 0 until count) {
                val start = System.nanoTime()
                val ledger = Ledger()
                val keys = ArrayList<Int>(length)
                var rest = number
                while (keys.size < length) {
                    keys.add(rest % KEYS)
                    rest /= KEYS
                }
                val prepared = System.nanoTime()
                var steps = 0
                var duplicate = false
                var agrees = true
                while (agrees && steps < length) {
                    val key = keys[steps]
                    val first = keys.indexOf(key) == steps
                    duplicate = duplicate || !first
                    agrees = ledger.accept(key) == first
                    steps++
                }
                judging += System.nanoTime() - prepared
                setup += prepared - start
                // Only the prefix that was actually executed.
                cases++
                if (duplicate) duplicates++
                longest = maxOf(longest, steps)
                if (!agrees) {
                    counterexample = "keys=${keys.subList(0, steps)}"
                    break@search
                }
            }
        }
        System.getenv("FORMAL_PARTS")?.let { parts ->
            val replay = counterexample?.let { ",\"replay\":\"$it\"" }.orEmpty()
            Files.writeString(
                Path.of(parts, "accepts-each-key-once.json"),
                "{\"workload\":{\"cases\":$cases,\"rejected\":0,\"class_hits\":{\"duplicate\":$duplicates}," +
                    "\"sequence_limit\":$LIMIT,\"max_sequence\":$longest," +
                    "\"setup_ns\":$setup,\"judge_ns\":$judging}$replay}",
                StandardOpenOption.CREATE_NEW,
            )
        }
        assertNull(counterexample)
    }
}
