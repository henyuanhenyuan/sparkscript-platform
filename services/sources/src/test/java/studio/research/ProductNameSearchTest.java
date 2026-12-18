package studio.research;

import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.ArrayList;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static studio.research.SourceServer.JSON;

class ProductNameSearchTest {
    @Test void nameOnlyRequestsReachSearchAndReturnAValidTraceableReport() throws Exception {
        var upstream = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var terms = new ArrayList<String>();
        upstream.createContext("/api/v1/douyin/search/fetch_video_search_v1", exchange -> {
            try (exchange) {
                terms.add(JSON.readTree(exchange.getRequestBody()).path("keyword").asText());
                var reply = JSON.createObjectNode().put("code", 200);
                reply.putObject("data").putArray("data");
                byte[] body = JSON.writeValueAsBytes(reply);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        var collector = SourceServer.create(new InetSocketAddress("127.0.0.1", 0), "fixture-token");
        upstream.start();
        collector.start();
        try {
            var task = JSON.createObjectNode().put("productUrl", "").put("productName", "轻雾腮红液");
            task.putObject("_connections").putObject("tikhub").put("enabled", true)
                .put("baseUrl", "http://127.0.0.1:" + upstream.getAddress().getPort()).put("apiKey", "fixture");
            var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + collector.getAddress().getPort() + "/collect/discovery"))
                .header("Content-Type", "application/json").header("Authorization", "Bearer fixture-token")
                .POST(HttpRequest.BodyPublishers.ofString(task.toString())).build();
            var response = HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
            assertEquals(200, response.statusCode(), response.body());
            var report = JSON.readTree(response.body());
            assertEquals(java.util.List.of("轻雾腮红液"), terms);
            assertTrue(report.path("searchSucceeded").asBoolean());
            assertEquals(DouyinSource.searchPage("轻雾腮红液"), report.path("sourceUrl").asText());
            for (String field : java.util.List.of("productUrl", "resolvedProductUrl"))
                assertTrue(!report.hasNonNull(field), "A name search must not invent a product URL: " + field);
            assertEquals(0, report.at("/searches/0/candidates").asInt(-1));
        } finally {
            collector.stop(0);
            upstream.stop(0);
        }
    }
}
