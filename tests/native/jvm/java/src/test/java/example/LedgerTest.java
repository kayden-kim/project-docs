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
        search:
        for (int length = 1, count = KEYS; length <= LIMIT; length++, count *= KEYS) {
            for (int number = 0; number < count; number++) {
                Ledger ledger = new Ledger();
                List<Integer> keys = new ArrayList<>(length);
                boolean duplicate = false;
                for (int rest = number; keys.size() < length && counterexample == null; rest /= KEYS) {
                    int key = rest % KEYS;
                    boolean first = !keys.contains(key);
                    duplicate |= !first;
                    keys.add(key);
                    if (ledger.accept(key) != first) {
                        counterexample = "keys=" + keys;
                    }
                }
                // Only the prefix that was actually executed.
                cases++;
                duplicates += duplicate ? 1 : 0;
                longest = Math.max(longest, keys.size());
                if (counterexample != null) {
                    break search;
                }
            }
        }
        String parts = System.getenv("FORMAL_PARTS");
        if (parts != null) {
            String replay = counterexample == null ? "" : ",\"replay\":\"" + counterexample + "\"";
            Files.writeString(Path.of(parts, "accepts-each-key-once.json"),
                    "{\"workload\":{\"cases\":" + cases + ",\"class_hits\":{\"duplicate\":" + duplicates
                            + "},\"sequence_limit\":" + LIMIT + ",\"max_sequence\":" + longest + "}" + replay + "}",
                    StandardOpenOption.CREATE_NEW);
        }
        assertNull(counterexample);
    }
}
