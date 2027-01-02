package example;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.fail;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class ChecksTest {
    static class PriceBroken extends AssertionError {
        PriceBroken(String message) {
            super(message);
        }
    }

    @Test
    void passes() {}

    @Test
    void assertion() {
        assertEquals(3, 1 + 1);
    }

    @Test
    void assertionWithMessage() {
        fail("negative balance");
    }

    @Test
    void customAssertion() {
        throw new PriceBroken("negative balance");
    }

    @Test
    void missingException() {
        assertThrows(IllegalArgumentException.class, () -> {});
    }

    @Test
    void wrongException() {
        assertThrows(IllegalArgumentException.class, () -> Integer.valueOf(1).wait());
    }

    @Test
    void runtimeException() {
        throw new IllegalStateException("negative balance");
    }

    @Test
    void errorCausedByAssertion() {
        throw new RuntimeException(new AssertionError("negative balance"));
    }
}

class SetupTest {
    @BeforeEach
    void connect() {
        throw new IllegalStateException("no database");
    }

    @Test
    void neverStarts() {}
}

class SuiteSetupTest {
    @BeforeAll
    static void connect() {
        throw new IllegalStateException("no database");
    }

    @Test
    void neverRuns() {}
}

class TeardownTest {
    @AfterEach
    void unlock() {
        throw new IllegalStateException("lock is still held");
    }

    @Test
    void passes() {}

    @Test
    void assertion() {
        assertEquals(3, 1 + 1);
    }
}

class SuiteTeardownTest {
    @AfterAll
    static void unlock() {
        assertEquals(3, 1 + 1);
    }

    @Test
    void passes() {}
}
