package example;

import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;
import net.jqwik.api.AfterFailureMode;
import net.jqwik.api.Arbitraries;
import net.jqwik.api.Arbitrary;
import net.jqwik.api.ForAll;
import net.jqwik.api.GenerationMode;
import net.jqwik.api.Property;
import net.jqwik.api.Provide;
import net.jqwik.api.lifecycle.AddLifecycleHook;
import net.jqwik.api.lifecycle.AroundPropertyHook;
import net.jqwik.api.lifecycle.PropertyExecutionResult;
import net.jqwik.api.lifecycle.PropertyExecutor;
import net.jqwik.api.lifecycle.PropertyLifecycleContext;

/**
 * jqwik generates key sequences and shrinks a failing one. It generates inside the library, so this
 * test measures no generation time.
 */
class LedgerPropertyTest {
    private static final int KEYS = 4;
    private static final int LIMIT = 4;
    // The same pinned versions and seed generate and shrink the same sequences.
    private static final String SEED = "20270101";

    // jqwik keeps one instance for all tries of a property.
    private Meter meter;

    // RANDOMIZED: a domain with fewer values than tries would otherwise be enumerated.
    // RANDOM_SEED: the fixed seed still wins, and no earlier sample is tried first.
    @Property(seed = SEED, tries = 1000, generation = GenerationMode.RANDOMIZED,
            afterFailure = AfterFailureMode.RANDOM_SEED)
    @AddLifecycleHook(Measure.class)
    void acceptsEachKeyOnce(@ForAll("sequences") List<Integer> keys) {
        meter.start();
        Ledger ledger = new Ledger();
        meter.prepared();
        int steps = 0;
        boolean duplicate = false, retry = false, agrees = true;
        for (; agrees && steps < keys.size(); steps++) {
            int key = keys.get(steps);
            boolean first = keys.indexOf(key) == steps;
            duplicate |= !first;
            retry |= steps > 0 && keys.get(steps - 1) == key;
            agrees = ledger.accept(key) == first;
        }
        meter.judged(agrees, steps, Map.of("duplicate", duplicate, "retry", retry));
        assertTrue(agrees, "keys=" + keys.subList(0, steps));
    }

    @Provide
    Arbitrary<List<Integer>> sequences() {
        return Arbitraries.integers().between(0, KEYS - 1).list().ofMinSize(1).ofMaxSize(LIMIT);
    }

    /** Only the property result names the sample that jqwik reduced to. */
    static final class Measure implements AroundPropertyHook {
        @Override
        public PropertyExecutionResult aroundProperty(PropertyLifecycleContext context, PropertyExecutor property)
                throws Throwable {
            LedgerPropertyTest test = (LedgerPropertyTest) context.testInstance();
            // Surefire reports a jqwik test by the simple class name.
            test.meter = new Meter(
                    context.containerClass().getSimpleName() + "." + context.targetMethod().getName(), LIMIT);
            PropertyExecutionResult result = property.execute();
            Throwable thrown = result.throwable().orElse(null);
            // Any other throwable is no verdict; the report already counts it as an error.
            if (thrown == null || thrown instanceof AssertionError) {
                test.meter.write(result.falsifiedParameters()
                        .map(sample -> "keys=" + sample.get(0) + " seed=" + SEED)
                        .orElse(null));
            }
            return result;
        }
    }
}
