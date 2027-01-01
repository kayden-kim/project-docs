package example;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.TreeMap;
import java.util.stream.Collectors;
import org.junit.jupiter.api.TestInfo;

/**
 * Measures the property cases of one test method; the test owns its inputs, expectations and verdicts.
 * Make one per test and worker thread. Each case is start, build the input and product state, prepared,
 * judge, judged; a discarded input calls reject. Counting stops at the first case that fails or throws:
 * what follows is shrinking or replay.
 * A test that builds the input itself builds it first and calls generated, so that generation_ns holds that time
 * and setup_ns does not. A library generates outside of the case: do not call generated there.
 */
final class Meter {
    private final String testId;
    private final int sequenceLimit;
    private final Map<String, Integer> classes = new TreeMap<>();
    private int cases, rejected, longest;
    private long generation, setup, judging, started, built, ready;
    private boolean open, failed, generated;
    private boolean completeGeneration = true;

    Meter(TestInfo test, int sequenceLimit) {
        this(test.getTestClass().orElseThrow().getName() + "." + test.getTestMethod().orElseThrow().getName(),
                sequenceLimit);
    }

    /** {@code testId} is the class and method as the JUnit report names them. */
    Meter(String testId, int sequenceLimit) {
        this.testId = testId;
        this.sequenceLimit = sequenceLimit;
    }

    void start() {
        failed |= open; // The previous case threw before its verdict.
        open = true;
        generated = false;
        started = built = ready = System.nanoTime();
    }

    /** The test has built this input itself; what follows until prepared is setup. */
    void generated() {
        generated = true;
        built = ready = System.nanoTime();
    }

    void prepared() {
        ready = System.nanoTime();
    }

    void reject() {
        open = false;
        if (!failed) {
            rejected++;
        }
    }

    /** {@code steps} were executed; {@code hits} maps each label to whether this case belongs to it. */
    void judged(boolean valid, int steps, Map<String, Boolean> hits) {
        long judged = System.nanoTime();
        open = false;
        if (!failed) {
            cases++;
            hits.forEach((name, hit) -> classes.merge(name, hit ? 1 : 0, Integer::sum));
            longest = Math.max(longest, steps);
            completeGeneration &= generated;
            generation += built - started;
            setup += ready - built;
            judging += judged - ready;
        }
        failed |= !valid;
    }

    /** Writes this worker's batch for the adapter. A plain test run has no FORMAL_PARTS. */
    void write(String replay) throws IOException {
        String parts = System.getenv("FORMAL_PARTS");
        if (parts == null) {
            return;
        }
        String hits = classes.entrySet().stream()
                .map(entry -> quote(entry.getKey()) + ":" + entry.getValue())
                .collect(Collectors.joining(",", "{", "}"));
        String part = "{\"test_id\":" + quote(testId) + ",\"workload\":{\"cases\":" + cases
                + ",\"rejected\":" + rejected + ",\"class_hits\":" + hits + ",\"sequence_limit\":" + sequenceLimit
                + ",\"max_sequence\":" + longest + (cases > 0 && completeGeneration ? ",\"generation_ns\":" + generation : "")
                + ",\"setup_ns\":" + setup + ",\"judge_ns\":" + judging + "}"
                + (replay == null ? "" : ",\"replay\":" + quote(replay)) + "}";
        Files.writeString(Files.createTempFile(Path.of(parts), "part-", ".json"), part);
    }

    private static String quote(String text) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : text.toCharArray()) {
            if (c == '"' || c == '\\') {
                out.append('\\').append(c);
            } else if (c < ' ') {
                out.append(String.format("\\u%04x", (int) c));
            } else {
                out.append(c);
            }
        }
        return out.append('"').toString();
    }
}
