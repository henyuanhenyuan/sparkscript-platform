package studio.research;

import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class MediaBridgeTest {
    @Test void webSearchRetainsLeadsEvenIfASlowerProviderTimesOut() throws Exception {
        String events = "{\"hit\":{\"url\":\"https://www.douyin.com/video/123\",\"title\":\"public\"}}\n"
            + "{\"warning\":\"a provider failed\"}\n{\"hit\":";
        var result = MediaBridge.searchResult(events.getBytes(StandardCharsets.UTF_8),false);
        assertEquals(1,result.path("hits").size());
        assertEquals(2,result.path("warnings").size());
    }

    // The build stage needs only its own JDK to test a real timed-out subprocess.
    public static class SlowSource {
        public static void main(String[] args) throws Exception {
            System.in.readAllBytes();
            System.out.println("{\"row\":{\"url\":\"fast\",\"likes\":5000}}");
            System.out.print("{\"row\":{\"url\":\"slow\"");
            System.out.flush();
            Thread.sleep(15000);
        }
    }

    @Test void timeoutCommitsOnlyCompleteVerifiedLines() throws Exception {
        var task = SourceServer.JSON.createObjectNode();
        var hits = task.putArray("hits");
        hits.addObject().put("url", "slow");
        hits.addObject().put("url", "fast");
        var binary = System.getProperty("os.name").startsWith("Windows") ? "java.exe" : "java";
        var executable = Path.of(System.getProperty("java.home"), "bin", binary).toString();
        var cp = System.getProperty("surefire.test.class.path", System.getProperty("java.class.path"));
        var output = MediaBridge.execute(new ProcessBuilder(executable, "-cp", cp, SlowSource.class.getName()),
                                         task, 3, "metadata");
        assertTrue(output.path("partial").asBoolean());
        assertEquals(1, output.path("rows").size());
        assertEquals("fast", output.path("rows").get(0).path("url").asText());
    }

    @Test void completedRowsRetainSearchOrderAndExcludeUnrequestedUrls() throws Exception {
        var task = SourceServer.JSON.createObjectNode();
        var hits = task.putArray("hits");
        hits.addObject().put("url", "first");
        hits.addObject().put("url", "second");
        var events = """
            {"row":{"url":"second"}}
            {"row":{"url":"unknown"}}
            {"row":{"url":"first"}}
            {"complete":true}
            """;
        var output = MediaBridge.metadataResult(events.getBytes(StandardCharsets.UTF_8), task, true);
        assertFalse(output.has("partial"));
        assertEquals(2, output.path("rows").size());
        assertEquals("first", output.path("rows").get(0).path("url").asText());
        assertEquals("second", output.path("rows").get(1).path("url").asText());
        assertThrows(VideoSources.Unavailable.class,
                () -> MediaBridge.metadataResult("{\"row\":".getBytes(StandardCharsets.UTF_8), task, false));
    }
}
