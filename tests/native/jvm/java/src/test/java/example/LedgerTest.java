package example;

import static org.junit.jupiter.api.Assertions.assertNull;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInfo;

/** Judges every key sequence up to LIMIT, shortest first: the first counterexample is a shortest one. */
class LedgerTest {
    private static final int KEYS = 4;
    private static final int LIMIT = 4;
    private TestInfo test;

    // Injected here: a parameter on the test method would change its name in the report.
    @BeforeEach
    void identify(TestInfo info) {
        test = info;
    }

    @Test
    void acceptsEachKeyOnce() throws IOException {
        Meter meter = new Meter(test, LIMIT);
        String counterexample = null;
        search:
        for (int length = 1, count = KEYS; length <= LIMIT; length++, count *= KEYS) {
            for (int number = 0; number < count; number++) {
                meter.start();
                List<Integer> keys = new ArrayList<>(length);
                for (int rest = number; keys.size() < length; rest /= KEYS) {
                    keys.add(rest % KEYS);
                }
                meter.generated();
                Ledger ledger = new Ledger();
                meter.prepared();
                int steps = 0;
                boolean duplicate = false, retry = false, agrees = true;
                for (; agrees && steps < length; steps++) {
                    int key = keys.get(steps);
                    boolean first = keys.indexOf(key) == steps;
                    duplicate |= !first;
                    retry |= steps > 0 && keys.get(steps - 1) == key;
                    agrees = ledger.accept(key) == first;
                }
                meter.judged(agrees, steps, Map.of("duplicate", duplicate, "retry", retry));
                if (!agrees) {
                    counterexample = "keys=" + keys.subList(0, steps);
                    break search;
                }
            }
        }
        meter.write(counterexample);
        assertNull(counterexample);
    }
}
