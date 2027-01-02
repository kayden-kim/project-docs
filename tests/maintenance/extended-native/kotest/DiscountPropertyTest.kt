package example

import io.kotest.matchers.ints.shouldBeLessThanOrEqual
import io.kotest.property.Arb
import io.kotest.property.PropTestConfig
import io.kotest.property.arbitrary.int
import io.kotest.property.assume
import io.kotest.property.checkAll
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.Test

// A tenth of the price. The contract caps it at 50, and the table of discount levels has an entry for each.
private fun discount(price: Int) = price / 10
private val LEVELS = (0..50).toList()

class DiscountPropertyTest {
    // Without DISCOUNT_SEED Kotest picks a seed itself, and prints it when the property fails.
    private val seeded = PropTestConfig(seed = System.getenv("DISCOUNT_SEED")?.toLong(), iterations = 100)
    private val prices = Arb.int(0..999)

    @Test
    fun passes(): Unit = runBlocking {
        checkAll(seeded, prices) { price -> discount(price) shouldBeLessThanOrEqual price }
    }

    @Test
    fun violated(): Unit = runBlocking {
        checkAll(seeded, prices) { price -> discount(price) shouldBeLessThanOrEqual 50 }
    }

    @Test
    fun crashes(): Unit = runBlocking {
        checkAll(seeded, prices) { price -> LEVELS[discount(price)] }
    }

    @Test
    fun starved(): Unit = runBlocking {
        checkAll(seeded, prices) { price -> assume(price > 999) }
    }
}
