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
        var count = 1
        search@ for (length in 1..LIMIT) {
            count *= KEYS
            for (number in 0 until count) {
                val ledger = Ledger()
                val keys = ArrayList<Int>(length)
                var duplicate = false
                var rest = number
                while (keys.size < length && counterexample == null) {
                    val key = rest % KEYS
                    rest /= KEYS
                    val first = key !in keys
                    duplicate = duplicate || !first
                    keys.add(key)
                    if (ledger.accept(key) != first) counterexample = "keys=$keys"
                }
                // Only the prefix that was actually executed.
                cases++
                if (duplicate) duplicates++
                longest = maxOf(longest, keys.size)
                if (counterexample != null) break@search
            }
        }
        System.getenv("FORMAL_PARTS")?.let { parts ->
            val replay = counterexample?.let { ",\"replay\":\"$it\"" }.orEmpty()
            Files.writeString(
                Path.of(parts, "accepts-each-key-once.json"),
                "{\"workload\":{\"cases\":$cases,\"class_hits\":{\"duplicate\":$duplicates}," +
                    "\"sequence_limit\":$LIMIT,\"max_sequence\":$longest}$replay}",
                StandardOpenOption.CREATE_NEW,
            )
        }
        assertNull(counterexample)
    }
}
