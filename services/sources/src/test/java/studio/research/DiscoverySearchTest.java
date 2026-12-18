package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static studio.research.SourceServer.JSON;

class DiscoverySearchTest {
    @Test void discoverySearchesTheProductCategoryAndRelatedCategories() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var terms = new ArrayList<String>();
        server.createContext("/api/v1/douyin/search/fetch_video_search_v1", exchange -> {
            try (exchange) {
                terms.add(JSON.readTree(exchange.getRequestBody()).path("keyword").asText());
                var reply = JSON.createObjectNode().put("code", 200);
                reply.putObject("data").put("status_code", 0).putArray("data");
                byte[] body = JSON.writeValueAsBytes(reply);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var task = ProductCardsTest.task().put("productName", "轻雾腮红液").put("category", "腮红");
            task.putArray("relatedCategories").add("液体腮红").add("双头腮红");
            new DouyinSource(new Connection(true, "http://127.0.0.1:" + server.getAddress().getPort(), "fixture"))
                .search(task, JSON.createObjectNode(), false);
            assertEquals(List.of("轻雾腮红液", "腮红", "液体腮红", "双头腮红"), terms);
        } finally { server.stop(0); }
    }

    @Test void linkedBackfillLooksUpPriorAnchorsOnlyForWorksFoundAgain() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var lookedUp=new CopyOnWriteArrayList<String>();
        server.createContext("/api/v1/douyin/app/v3/fetch_one_video_v2",exchange->{
            try (exchange) {
                String id=exchange.getRequestURI().getQuery().substring("aweme_id=".length());
                lookedUp.add(id);
                var result=JSON.createObjectNode();
                result.putObject("data").set("aweme_detail",ProductCardsTest.detail(id));
                byte[] bytes=JSON.writeValueAsBytes(result);
                exchange.sendResponseHeaders(200,bytes.length);
                exchange.getResponseBody().write(bytes);
            }
        });
        server.start();
        try {
            var task=ProductCardsTest.task().put("requireProductLinks",true);
            task.putArray("cartVideoIds").add("999").add("22");
            var report=JSON.createObjectNode();
            var rows=report.putArray("rows");
            for (String id:List.of("11","22")) rows.addObject().put("url",ProductCardsTest.url(id));
            var source=new DouyinSource(new Connection(true,"http://127.0.0.1:"+server.getAddress().getPort(),"fixture"));
            DouyinDiscovery.enrich(source,task,report,"benchmarks",1);
            assertEquals(List.of("22"),lookedUp);
            assertEquals(2,report.path("rows").size());
        } finally { server.stop(0); }
    }

    @Test void benchmarkKeywordUsesThePlannedSellingPointAndCategoryAcrossBrands() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var terms = new ArrayList<String>();
        server.createContext("/api/v1/douyin/search/fetch_video_search_v1", exchange -> {
            try (exchange) {
                terms.add(JSON.readTree(exchange.getRequestBody()).path("keyword").asText());
                var reply = JSON.createObjectNode().put("code", 200);
                reply.putObject("data").put("status_code", 0).putArray("data");
                byte[] body = JSON.writeValueAsBytes(reply);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var task = ProductCardsTest.task().put("productName", "木柯诗高光腮红液").put("query", "双头 腮红液");
            var result = JSON.createObjectNode();
            new DouyinSource(new Connection(true, "http://127.0.0.1:" + server.getAddress().getPort(), "fixture"))
                .search(task, result, true);
            assertEquals("双头 腮红液", terms.getFirst());
            assertEquals("双头 腮红液", result.at("/searches/0/searchQuery").asText());
        } finally {
            server.stop(0);
        }
    }

    @Test void usesTheProductKeywordAndKeepsTheFirstPageWhenPaginationFails() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var requests=new ArrayList<JsonNode>();
        server.createContext("/api/v1/douyin/search/fetch_video_search_v1",exchange->{
            try(exchange) {
                JsonNode query=JSON.readTree(exchange.getRequestBody());
                requests.add(query);
                if (query.path("cursor").asInt()>0) { exchange.sendResponseHeaders(500,-1); return; }
                var response=JSON.createObjectNode().put("code",200);
                var data=response.putObject("data").put("status_code",0).put("has_more",1)
                    .put("cursor",17).put("search_id","search-one").put("backtrace","next");
                var hits=data.putArray("data");
                hits.addObject().set("aweme_info",ProductCardsTest.detail("77"));
                hits.addObject().set("aweme_info",ProductCardsTest.detail("88").put("create_time",946684800));
                byte[] body=JSON.writeValueAsBytes(response);
                exchange.sendResponseHeaders(200,body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var source=new DouyinSource(new Connection(true,"http://127.0.0.1:"+server.getAddress().getPort(),"fixture"));
            var report=JSON.createObjectNode();
            source.search(ProductCardsTest.task().put("productName","【双11】轻雾腮红液"),report,false);
            assertEquals(2,requests.size());
            assertEquals("轻雾腮红液",requests.getFirst().path("keyword").asText());
            assertEquals("180",requests.getFirst().path("publish_time").asText());
            assertEquals("search-one",requests.getLast().path("search_id").asText());
            assertEquals("next",requests.getLast().path("backtrace").asText());
            assertEquals(1,report.path("leads").size());
            assertEquals("轻雾腮红液",report.at("/leads/0/searchQuery").asText());
            assertFalse(report.path("warnings").isEmpty());
            assertEquals("partial", report.at("/searches/0/status").asText());
            assertEquals(1, report.at("/searches/0/candidates").asInt());
            assertEquals(ProductCardsTest.url("77"), report.at("/searches/0/candidateUrls/0").asText());
        } finally { server.stop(0); }
    }

    @Test void oneSharedBudgetRefreshesExistingMatchedCardsAndKeepsUnknownNarrationPending() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var calls=new CopyOnWriteArrayList<String>();
        server.createContext("/api/v1/douyin/app/v3/fetch_one_video_v2",exchange->{
            try(exchange) {
                String id=exchange.getRequestURI().getQuery().substring("aweme_id=".length());
                calls.add(id);
                var detail=ProductCardsTest.detail(id).put("desc","没有形式标签的官方原文");
                detail.putObject("video").put("width",720).put("height",1280).put("duration",id.equals("111")?9900:28000);
                var response=JSON.createObjectNode();
                response.putObject("data").set("aweme_detail",detail);
                byte[] body=JSON.writeValueAsBytes(response);
                exchange.sendResponseHeaders(200,body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var source=new DouyinSource(new Connection(true,"http://127.0.0.1:"+server.getAddress().getPort(),"fixture"));
            var task=ProductCardsTest.task();
            task.putArray("formatCandidateIds").add("111").add("222").add("111");
            task.putArray("cardCandidateIds").add("333");
            var report=JSON.createObjectNode();
            var matched=report.putArray("leads").addObject().put("url",ProductCardsTest.url("111")).put("cardChecked",true).put("likes",0);
            matched.putArray("productCards").addObject().put("productId",ProductCardsTest.PID).put("matched",true);
            DouyinDiscovery.enrich(source,task,report,"discovery",3);
            assertEquals(List.of("111","222","333"),calls.stream().sorted().toList());
            assertEquals(1,report.path("rows").size());
            assertEquals("竖屏极短视频",report.at("/rows/0/format").asText());
            assertEquals(5310,report.at("/rows/0/likes").asInt());
            assertEquals(2,report.path("leads").size());
            for(var lead:report.path("leads")) assertFalse(lead.has("format"));
            assertEquals(2,report.path("formatAttemptedIds").size());
        } finally { server.stop(0); }
    }

    @Test void discoveryUsesLimitedDetailRequestsOnVerifiableWorksFirst() throws Exception {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var calls = new CopyOnWriteArrayList<String>();
        server.createContext("/api/v1/douyin/app/v3/fetch_one_video_v2", exchange -> {
            try (exchange) {
                String id = exchange.getRequestURI().getQuery().substring("aweme_id=".length());
                calls.add(id);
                var reply = JSON.createObjectNode();
                reply.putObject("data").set("aweme_detail", ProductCardsTest.detail(id));
                byte[] body = JSON.writeValueAsBytes(reply);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        server.start();
        try {
            var source = new DouyinSource(new Connection(true, "http://127.0.0.1:" + server.getAddress().getPort(), "fixture"));
            var report = JSON.createObjectNode();
            var leads = report.putArray("leads");
            leads.addObject().put("url", ProductCardsTest.url("10")).put("likes", 100);
            leads.addObject().put("url", ProductCardsTest.url("20")).put("likes", 6000);
            leads.addObject().put("url", ProductCardsTest.url("30")).put("likes", 100).put("format", "竖屏极短视频");
            DouyinDiscovery.enrich(source, ProductCardsTest.task(), report, "discovery", 2);
            assertEquals(List.of("20", "30"), calls.stream().sorted().toList());
        } finally {
            server.stop(0);
        }
    }
}
