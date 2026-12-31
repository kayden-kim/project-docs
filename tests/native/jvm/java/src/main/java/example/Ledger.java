package example;

import java.util.HashSet;
import java.util.Set;

/** Accept each request key once. */
public final class Ledger {
    private final Set<Integer> keys = new HashSet<>();

    public boolean accept(int key) {
        return keys.add(key);
    }
}
