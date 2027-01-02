import static org.junit.platform.engine.discovery.DiscoverySelectors.selectClass;
import static org.junit.platform.launcher.core.LauncherDiscoveryRequestBuilder.request;

import org.junit.platform.engine.TestExecutionResult;
import org.junit.platform.launcher.TestExecutionListener;
import org.junit.platform.launcher.TestIdentifier;
import org.junit.platform.launcher.TestPlan;
import org.junit.platform.launcher.core.LauncherFactory;

/** Prints what the JUnit Platform discovers in one class, then every node that it runs, as JSON lines. */
class PlatformListing {
    static void print(String phase, TestIdentifier node, String status) {
        System.out.printf("{\"phase\": \"%s\", \"type\": \"%s\", \"id\": \"%s\", \"name\": \"%s\"%s}%n", phase,
                node.getType(), node.getUniqueId(), node.getDisplayName(),
                status == null ? "" : ", \"status\": \"" + status + "\"");
    }

    static void visit(TestPlan plan, TestIdentifier node) {
        print("discovered", node, null);
        plan.getChildren(node).stream().sorted((a, b) -> a.getUniqueId().compareTo(b.getUniqueId()))
                .forEach(child -> visit(plan, child));
    }

    public static void main(String[] args) {
        var launcher = LauncherFactory.create();
        var plan = launcher.discover(request().selectors(selectClass(args[0])).build());
        plan.getRoots().forEach(root -> visit(plan, root));
        launcher.execute(plan, new TestExecutionListener() {
            @Override
            public void dynamicTestRegistered(TestIdentifier node) {
                print("registered", node, null);
            }

            @Override
            public void executionFinished(TestIdentifier node, TestExecutionResult result) {
                print("finished", node, result.getStatus().toString());
            }
        });
    }
}
