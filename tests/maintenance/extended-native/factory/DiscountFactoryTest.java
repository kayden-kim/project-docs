package example;

import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.DynamicContainer.dynamicContainer;
import static org.junit.jupiter.api.DynamicTest.dynamicTest;

import java.util.stream.IntStream;
import java.util.stream.Stream;
import org.junit.jupiter.api.DynamicNode;
import org.junit.jupiter.api.DynamicTest;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestFactory;

class DiscountFactoryTest {
    // A tenth of the price. The contract caps it at 50.
    private static int discount(int price) {
        return price / 10;
    }

    private static Stream<DynamicTest> capped(int... prices) {
        return IntStream.of(prices).mapToObj(price -> dynamicTest("price " + price,
                () -> assertTrue(discount(price) <= 50, "discount " + discount(price) + " exceeds 50")));
    }

    @Test
    void fixed() {
        assertTrue(discount(500) <= 50);
    }

    @TestFactory
    Stream<DynamicTest> prices() {
        return capped(0, 500, 510);
    }

    @TestFactory
    Stream<DynamicNode> grouped() {
        return Stream.of(dynamicContainer("low", capped(0)), dynamicContainer("high", capped(0, 999)));
    }
}
