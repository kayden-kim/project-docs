package example;

import static org.junit.jupiter.api.Assertions.assertNull;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Judges every key sequence up to LIMIT, shortest first: the first counterexample is a shortest one. */
class LedgerTest {
    private static final int KEYS = 4;
    private static final int LIMIT = 4;

    @Test
    void acceptsEachKeyOnce() throws IOException {
        int cases = 0, duplicates = 0, longest = 0;
        String counterexample = null;
        // Summed over the judged sequences only: building the input and ledger, then judging it.
        long setup = 0, judging = 0;
        search:
        for (int length = 1, count = KEYS; length <= LIMIT; length++, count *= KEYS) {
            for (int number = 0; number < count; number++) {
                long start = System.nanoTime();
                Ledger ledger = new Ledger();
                List<Integer> keys = new ArrayList<>(length);
                for (int rest = number; keys.size() < length; rest /= KEYS) {
                    keys.add(rest % KEYS);
                }
                long prepared = System.nanoTime();
                int steps = 0;
                boolean duplicate = false, agrees = true;
                for (; agrees && steps < length; steps++) {
                    int key = keys.get(steps);
                    boolean first = keys.indexOf(key) == steps;
                    duplicate |= !first;
                    agrees = ledger.accept(key) == first;
                }
                judging += System.nanoTime() - prepared;
                setup += prepared - start;
                // Only the prefix that was actually executed.
                cases++;
                duplicates += duplicate ? 1 : 0;
                longest = Math.max(longest, steps);
                if (!agrees) {
                    counterexample = "keys=" + keys.subList(0, steps);
                    break search;
                }
            }
        }
        String parts = System.getenv("FORMAL_PARTS");
        if (parts != null) {
            String replay = counterexample == null ? "" : ",\"replay\":\"" + counterexample + "\"";
            Files.writeString(Path.of(parts, "accepts-each-key-once.json"),
                    "{\"workload\":{\"cases\":" + cases + ",\"rejected\":0,\"class_hits\":{\"duplicate\":" + duplicates
                            + "},\"sequence_limit\":" + LIMIT + ",\"max_sequence\":" + longest
                            + ",\"setup_ns\":" + setup + ",\"judge_ns\":" + judging + "}" + replay + "}",
                    StandardOpenOption.CREATE_NEW);
        }
        assertNull(counterexample);
    }
}
