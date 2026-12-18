package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static studio.research.SourceServer.JSON;

class BenchmarkSearchTest {
    @Test void legacyMatcherUsesVideoTextCategoryAndQueryPoint() throws Exception {
        var task = JSON.createObjectNode().put("category", "腮红")
            .put("query", "自然显色 腮红").put("candidateCount", 3);
        var report = JSON.createObjectNode();
        var rows = report.putArray("rows");
        for (int id = 1; id <= 3; id++) {
            var row = rows.addObject().put("url", "https://www.douyin.com/video/" + id)
                .put("publishedAt", LocalDate.now(ZoneId.of("Asia/Shanghai")).toString())
                .put("title", id == 3 ? "下班路上的随手记录" : "腮红自然显色");
            row.putArray("productCards").addObject().put("url", "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + ProductCardsTest.PID)
                .put("title", id == 1 ? "腮红刷" : id == 2 ? "轻雾腮红液" : "自然显色腮红");
        }
        SimilarVideos.select(task, report);
        assertEquals(2, report.path("rows").size());
        assertEquals("https://www.douyin.com/video/1", report.at("/rows/0/url").asText());
        assertEquals("https://www.douyin.com/video/2", report.at("/rows/1/url").asText());
        assertFalse(report.at("/rows/0").has("sameCategory"));
        assertFalse(report.at("/rows/0").has("sameSellingPoint"));
    }

    @Test void detailedSearchUsesTheReturnedWorkAndKeepsThePageCursor() throws Exception {
        var response = JSON.createObjectNode().put("code",200);
        var data=response.putObject("data").put("cursor",16).put("has_more",1);
        var hits=data.putArray("business_data");
        hits.addObject().putObject("data").set("aweme_info", ProductCardsTest.detail("52"));
        hits.addObject().putObject("data").put("suggestion","52");
        var page=DouyinBenchmarkPage.parse(response,true);
        assertEquals(16,page.cursorData().path("cursor").asInt());
        assertEquals(1,page.works().size());
        assertEquals("52",page.works().get(0).path("aweme_id").asText());
        assertTrue(page.detailed());
    }

    @Test void privateSearchReportsExecutedZeroAndFailedWithoutExposingTheInternalAddress() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var queries = new ArrayList<String>();
        server.createContext("/search", exchange -> {
            try (exchange) {
                String request = exchange.getRequestURI().getQuery();
                queries.add(request);
                if (queries.size() == 2) { exchange.sendResponseHeaders(503,-1); return; }
                var result = JSON.createObjectNode();
                result.putArray("results");
                byte[] body = JSON.writeValueAsBytes(result);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var task = JSON.createObjectNode().put("query","保湿 面膜").put("productName","样品");
            var report = JSON.createObjectNode();
            new WebDiscovery(new Connection(true, "http://127.0.0.1:" + server.getAddress().getPort(),"private"))
                .benchmarks(task, report);
            assertEquals(2, queries.size());
            assertEquals(2, report.path("searches").size());
            assertEquals("SearXNG", report.at("/searches/0/provider").asText());
            assertEquals("completed", report.at("/searches/0/status").asText());
            assertEquals(0, report.at("/searches/0/candidates").asInt());
            assertTrue(report.at("/searches/0/searchUrl").isMissingNode());
            assertEquals("failed", report.at("/searches/1/status").asText());
            assertTrue(report.at("/searches/1/candidates").isNull());
            assertFalse(report.toString().contains("127.0.0.1"));
        } finally {
            server.stop(0);
        }
    }

    private static void hit(ArrayNode hits, int id, int likes, int followers, int daysAgo) {
        var video = hits.addObject().putObject("aweme_info");
        video.put("aweme_id", Integer.toString(id)).put("desc", "候选" + id)
            .put("create_time", Instant.now().minus(daysAgo, ChronoUnit.DAYS).getEpochSecond());
        video.putObject("statistics").put("digg_count", likes);
        video.putObject("author").put("follower_count", followers);
    }

    @Test void searchesEachTermAndRefillsOnlyVacantSlotsWithDistinctRankedVideos() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var requests = new ArrayList<JsonNode>();
        server.createContext("/api/v1/douyin/search/fetch_video_search_v1", exchange -> {
            try (exchange) {
                var request = JSON.readTree(exchange.getRequestBody());
                requests.add(request);
                var response = JSON.createObjectNode();
                var data = response.putObject("data");
                var hits = data.putArray("data");
                switch (request.path("keyword").asText()) {
                    case "保湿 唇膜" -> {
                        hit(hits, 1, 9000, 200, 1); // already seen
                        hit(hits, 2, 8000, 50001, 2); // exceeds follower limit
                        hit(hits, 3, 1000, 300, 90); // outside the 90-day window
                        if (request.path("cursor").asInt() == 0) data.put("has_more", 1).put("cursor", 4);
                        else hit(hits, 4, 25, 50000, 1);
                    }
                    case "唇膜" -> { hit(hits, 4, 30, 50000, 30); hit(hits, 5, 50, 300, 89); }
                    case "润唇" -> { /* executed, zero results */ }
                    default -> { exchange.sendResponseHeaders(500, -1); return; }
                }
                byte[] body = JSON.writeValueAsBytes(response);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var task = JSON.createObjectNode().put("query","保湿 唇膜").put("candidateCount",3).put("requestedSlots",2);
            var today = LocalDate.now(ZoneId.of("Asia/Shanghai"));
            task.putObject("benchmarkPublicationWindow").put("start",today.minusDays(89).toString()).put("end",today.toString());
            task.putArray("searchQueries").add("保湿 唇膜").add("唇膜").add("润唇").add("故障");
            task.putArray("excludedVideoIds").add("dy_1");
            var result = JSON.createObjectNode();
            new DouyinSource(new Connection(true, "http://127.0.0.1:" + server.getAddress().getPort(), "fixture"))
                .search(task,result,true);
            assertEquals(List.of("保湿 唇膜","保湿 唇膜","唇膜","润唇","故障"),requests.stream().map(r -> r.path("keyword").asText()).toList());
            assertTrue(requests.stream().allMatch(r -> r.path("sort_type").asText().equals("2") && r.path("publish_time").asText().equals("180")));
            assertEquals(2, result.path("rows").size());
            assertEquals("5", result.at("/rows/0/id").asText());
            assertEquals(today.minusDays(89).toString(), result.at("/rows/0/publishedAt").asText());
            assertEquals("4", result.at("/rows/1/id").asText());
            assertEquals("唇膜", result.at("/rows/1/query").asText());
            assertEquals(30, result.at("/rows/1/likes").asInt());
            assertTrue(result.at("/rows/1/interactionEvidenceUrl").asText().endsWith("/4"));
            assertFalse(result.at("/rows/1").has("commerce"));
            assertEquals(4, result.path("searches").size());
            assertEquals(0, result.at("/searches/2/candidates").asInt());
            assertEquals("failed",result.at("/searches/3/status").asText());
            assertTrue(result.at("/searches/3/candidates").isNull());
            assertTrue(result.path("warnings").size() > 0);
        } finally {
            server.stop(0);
        }
    }
}
