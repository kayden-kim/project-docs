import org.junit.*;
public class ChecksTest {
    @BeforeClass public static void connect() { throw new IllegalStateException("no database"); }
    @Test public void neverRuns() {}
}
