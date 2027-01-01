package example;

import static org.junit.jupiter.api.Assertions.assertNull;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInfo;

/** Judges every order sequence up to LIMIT through the service, and so through the core module. */
class RefundsTest {
    private static final int ORDERS = 4;
    private static final int LIMIT = 4;
    private TestInfo test;

    @BeforeEach
    void identify(TestInfo info) {
        test = info;
    }

    @Test
    void refundsEachOrderOnce() throws IOException {
        Meter meter = new Meter(test, LIMIT);
        String counterexample = null;
        search:
        for (int length = 1, count = ORDERS; length <= LIMIT; length++, count *= ORDERS) {
            for (int number = 0; number < count; number++) {
                meter.start();
                List<Integer> orders = new ArrayList<>(length);
                for (int rest = number; orders.size() < length; rest /= ORDERS) {
                    orders.add(rest % ORDERS);
                }
                meter.generated();
                Refunds refunds = new Refunds();
                meter.prepared();
                int steps = 0, total = 0;
                boolean duplicate = false, retry = false, agrees = true;
                for (; agrees && steps < length; steps++) {
                    int order = orders.get(steps);
                    boolean first = orders.indexOf(order) == steps;
                    total += first ? order + 1 : 0;
                    duplicate |= !first;
                    retry |= steps > 0 && orders.get(steps - 1) == order;
                    agrees = refunds.refund(order, order + 1) == total;
                }
                meter.judged(agrees, steps, Map.of("duplicate", duplicate, "retry", retry));
                if (!agrees) {
                    counterexample = "orders=" + orders.subList(0, steps);
                    break search;
                }
            }
        }
        meter.write(counterexample);
        assertNull(counterexample);
    }
}
