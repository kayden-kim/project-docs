package example

import java.nio.file.Files
import java.nio.file.Path
import org.junit.jupiter.api.TestInfo

/**
 * Measures the property cases of one test method; the test owns its inputs, expectations and verdicts.
 * Make one per test and worker thread. Each case is start, build the input and product state, prepared,
 * judge, judged; a discarded input calls reject. Counting stops at the first case that fails or throws:
 * what follows is shrinking or replay.
 * A test that builds the input itself builds it first and calls generated, so that generation_ns holds that time
 * and setup_ns does not. A library generates outside of the case: do not call generated there.
 */
internal class Meter(test: TestInfo, private val sequenceLimit: Int) {
    private val testId = "${test.testClass.get().name}.${test.testMethod.get().name}"
    private val classes = sortedMapOf<String, Int>()
    private var cases = 0
    private var rejected = 0
    private var longest = 0
    private var generation = 0L
    private var setup = 0L
    private var judging = 0L
    private var started = 0L
    private var built = 0L
    private var ready = 0L
    private var open = false
    private var failed = false
    private var generated = false
    private var completeGeneration = true

    fun start() {
        failed = failed || open // The previous case threw before its verdict.
        open = true
        generated = false
        started = System.nanoTime()
        built = started
        ready = started
    }

    /** The test has built this input itself; what follows until prepared is setup. */
    fun generated() {
        generated = true
        built = System.nanoTime()
        ready = built
    }

    fun prepared() {
        ready = System.nanoTime()
    }

    fun reject() {
        open = false
        if (!failed) rejected++
    }

    /** [steps] were executed; [hits] maps each label to whether this case belongs to it. */
    fun judged(valid: Boolean, steps: Int, hits: Map<String, Boolean>) {
        val judged = System.nanoTime()
        open = false
        if (!failed) {
            cases++
            for ((name, hit) in hits) classes[name] = (classes[name] ?: 0) + if (hit) 1 else 0
            longest = maxOf(longest, steps)
            completeGeneration = completeGeneration && generated
            generation += built - started
            setup += ready - built
            judging += judged - ready
        }
        failed = failed || !valid
    }

    /** Writes this worker's batch for the adapter. A plain test run has no FORMAL_PARTS. */
    fun write(replay: String?) {
        val parts = System.getenv("FORMAL_PARTS") ?: return
        val hits = classes.entries.joinToString(",", "{", "}") { "${quote(it.key)}:${it.value}" }
        val generationField = if (cases > 0 && completeGeneration) "\"generation_ns\":$generation," else ""
        val part = "{\"test_id\":${quote(testId)},\"workload\":{\"cases\":$cases,\"rejected\":$rejected," +
            "\"class_hits\":$hits,\"sequence_limit\":$sequenceLimit,\"max_sequence\":$longest," +
            "$generationField\"setup_ns\":$setup,\"judge_ns\":$judging}" +
            replay?.let { ",\"replay\":${quote(it)}" }.orEmpty() + "}"
        Files.writeString(Files.createTempFile(Path.of(parts), "part-", ".json"), part)
    }
}

private fun quote(text: String) = buildString {
    append('"')
    for (c in text) {
        when {
            c == '"' || c == '\\' -> append('\\').append(c)
            c < ' ' -> append("\\u%04x".format(c.code))
            else -> append(c)
        }
    }
    append('"')
}
