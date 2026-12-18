package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static studio.research.SourceServer.JSON;

class ProductCardsTest {
    static final String PID="3841911685371789724", PROMOTION="3842078785327464485";
    static String url(String id) { return "https://www.douyin.com/video/"+id; }
    static ObjectNode task() {
        return JSON.createObjectNode().put("productUrl","https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id="+PID)
            .put("windowStart","2026-01-01").put("windowEnd","2026-12-02");
    }
    static ObjectNode detail(String vid) {
        var data=JSON.createObjectNode().put("aweme_id",vid).put("desc","作者原文 #真人口播").put("create_time",1780488000);
        data.putObject("statistics").put("digg_count",5310);
        var cards=JSON.createArrayNode();
        cards.addObject().put("product_id",PID).put("promotion_id",PROMOTION).put("card_url","https://example.test/advert")
            .put("product_detail_schema","sslocal://ec_goods_detail");
        cards.addObject().put("product_id","902").put("product_name","另一商品");
        cards.addObject().put("product_id",PID).put("promotion_id",PROMOTION);
        data.putObject("anchor_info").put("extra",cards.toString());
        return data;
    }

    @Test void productIdsAreScopedToAnchorsNotDescriptionsOrRedirectTemplates() {
        var cards=ProductCards.read(detail("7714528557942312243"),PID);
        assertEquals(2,cards.size());
        assertEquals("video_anchor",cards.get(0).path("source").asText());
        assertEquals(PROMOTION,cards.get(0).path("promotionId").asText());
        assertEquals("",cards.get(0).path("title").asText());
        assertEquals(task().path("productUrl").asText(),cards.get(0).path("url").asText());
        assertTrue(cards.get(0).path("matched").asBoolean());
        assertFalse(cards.get(1).path("matched").asBoolean());
        assertEquals("另一商品",cards.get(1).path("title").asText());
        var plain=JSON.createObjectNode().put("desc",task().path("productUrl").asText());
        plain.putObject("misc").put("product_id",PID);
        assertTrue(ProductCards.read(plain,PID).isEmpty());
    }

    @Test void readsDirectProductAndPromotionFromVerifiedCommonAnchorLocations() {
        var item = JSON.createObjectNode().put("aweme_id","7710593640448610161");
        var nativeCards = JSON.createArrayNode();
        nativeCards.addObject().put("product_id",PID).put("promotion_id",PROMOTION).put("product_name","本品");
        var common = item.putObject("common_anchor");
        common.putObject("basic_info").put("extra", nativeCards.toString());
        assertEquals(1, ProductCards.read(item, PID).size());
        common.putArray("anchor_scene_info_list").addObject().put("extra", nativeCards.toString());
        item.putObject("anchor_info").put("extra", nativeCards.toString());
        var cards = ProductCards.read(item, PID);
        assertEquals(1, cards.size());
        assertEquals(PROMOTION, cards.get(0).path("promotionId").asText());
        assertTrue(cards.get(0).path("matched").asBoolean());
        common.remove("basic_info");
        item.withObject("/anchor_info").put("extra","{broken");
        assertEquals(cards, ProductCards.read(item, PID));
    }

    @Test void genericCommerceDataAndNestedRecommendationsAreNotProductAttachments() {
        var unrelated = JSON.createArrayNode();
        unrelated.addObject().put("product_id",PID).put("promotion_id",PROMOTION);
        var item = JSON.createObjectNode().put("aweme_id","7711170621090188598");
        item.set("commerce_info", unrelated);
        item.set("promotions", unrelated);
        item.set("anchors", unrelated);
        var malformed = JSON.createArrayNode();
        malformed.addObject().put("product_id", PID);
        malformed.addObject().put("promotion_id", PROMOTION);
        malformed.addObject().set("product_list", unrelated);
        malformed.addObject().put("product_id", PID).put("promotion_id", PROMOTION).put("aweme_id","111");
        var common = item.putObject("common_anchor");
        common.putObject("basic_info").put("extra", malformed.toString());
        common.putArray("anchor_scene_info_list").addObject().put("aweme_id","111").set("extra",unrelated);
        assertTrue(ProductCards.read(item, PID).isEmpty());
    }

    @Test void missingAuthorizationKeepsOriginalLeadsUncheckedAndDoesNotCreateHistoricalVideoData() throws Exception {
        var source = new DouyinSource(new Connection(false,"https://api.tikhub.io",""));
        var report = JSON.createObjectNode();
        report.putArray("leads").addObject().put("url",url("222")).put("title","原有线索").put("platform","抖音");
        var input = task();
        input.putArray("cardCandidateIds").add("111");
        DouyinDiscovery.enrich(source,input,report,"discovery",4);
        assertEquals(1,report.path("leads").size());
        assertFalse(report.at("/leads/0/cardChecked").asBoolean());
        assertEquals(0,report.at("/leads/0/productCards").size());
        assertEquals("原有线索",report.at("/leads/0/title").asText());
        assertEquals(0,report.path("rows").size());
    }

    @Test void shareVideoCanIdentifyOneProductAndNeverGuessesFromAnEmptyOrAmbiguousCart() throws Exception {
        var http = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        var terms = new CopyOnWriteArrayList<String>();
        http.createContext("/api/v1/douyin/app/v3/fetch_one_video_v2", exchange -> {
            try (exchange) {
                String id = exchange.getRequestURI().getQuery().substring("aweme_id=".length());
                var video = detail(id);
                if (id.equals("11")) {
                    var anchors = JSON.createArrayNode();
                    anchors.addObject().put("product_id", PID).put("product_name", "清透腮红液");
                    anchors.addObject().put("product_id", PID).put("promotion_id", PROMOTION);
                    video.withObject("/anchor_info").put("extra", anchors.toString());
                }
                if (id.equals("22")) video.remove("anchor_info");
                var response = JSON.createObjectNode();
                response.putObject("data").set("aweme_detail", video);
                byte[] body = JSON.writeValueAsBytes(response);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        http.createContext("/api/v1/douyin/search/fetch_video_search_v1", exchange -> {
            try (exchange) {
                terms.add(JSON.readTree(exchange.getRequestBody()).path("keyword").asText());
                var response = JSON.createObjectNode().put("code", 200);
                response.putObject("data").putArray("data");
                byte[] body = JSON.writeValueAsBytes(response);
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            }
        });
        http.start();
        try {
            String share = "https://www.iesdouyin.com/share/video/11/";
            var input = task().put("productUrl", share);
            input.putObject("_connections").putObject("tikhub").put("enabled", true)
                .put("baseUrl", "http://127.0.0.1:" + http.getAddress().getPort()).put("apiKey", "fixture");
            var sources = new VideoSources();
            var report = sources.collect("discovery", input.deepCopy());
            assertEquals(share, report.path("productUrl").asText());
            assertEquals(task().path("productUrl").asText(), report.path("resolvedProductUrl").asText());
            assertEquals(List.of("清透腮红液"), terms);
            var empty = assertThrows(VideoSources.Unavailable.class,
                () -> sources.collect("discovery", input.deepCopy().put("productUrl", "https://www.iesdouyin.com/share/video/22/")));
            assertTrue(empty.getMessage().contains("未返回可核对的小黄车商品"));
            var ambiguous = assertThrows(VideoSources.Unavailable.class,
                () -> sources.collect("discovery", input.deepCopy().put("productUrl", url("33"))));
            assertTrue(ambiguous.getMessage().contains("多个商品"));
            assertEquals(1, terms.size());
        } finally {
            http.stop(0);
        }
    }

    @Test void cartsOnlyUsesRequestedDetailIdsAndReportsAnEmptyCartAsChecked() throws Exception {
        var http=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var calls=new ConcurrentHashMap<String,Integer>();
        http.createContext("/",exchange->{
            String path=exchange.getRequestURI().getPath();
            calls.merge(path,1,Integer::sum);
            String id=exchange.getRequestURI().getQuery().substring("aweme_id=".length());
            calls.merge(id,1,Integer::sum);
            var video=detail(id);
            if (id.equals("222")) video.remove("anchor_info");
            var response=JSON.createObjectNode();
            response.putObject("data").set("aweme_detail",video);
            var bytes=JSON.writeValueAsBytes(response);
            exchange.sendResponseHeaders(200,bytes.length);
            try(var out=exchange.getResponseBody()){out.write(bytes);}
        });
        http.start();
        try {
            var sources=new VideoSources();
            var input=task();
            String canonical=input.path("productUrl").asText();
            input.put("productUrl","https://example.test/short").put("resolvedUrl",canonical);
            var providers=input.putObject("_connections");
            String base="http://127.0.0.1:"+http.getAddress().getPort();
            providers.putObject("tikhub").put("enabled",true).put("baseUrl",base).put("apiKey","fixture");
            providers.putObject("searxng").put("enabled",true).put("baseUrl",base);
            input.putArray("cardCandidateIds").add("111").add("222").add("111");
            var report=sources.collect("carts",input.deepCopy());
            assertEquals(Map.of("111",1,"222",1,"/api/v1/douyin/app/v3/fetch_one_video_v2",2),calls);
            assertEquals(canonical,report.path("resolvedProductUrl").asText());
            assertEquals("[\"111\",\"222\"]",report.path("cardAttemptedIds").toString());
            assertTrue(report.at("/rows/0/productCards/0/matched").asBoolean());
            assertEquals(url("222"),report.at("/leads/0/url").asText());
            assertTrue(report.at("/leads/0/cardChecked").asBoolean());
            assertEquals(0,report.at("/leads/0/productCards").size());
            providers.putObject("tikhub").put("enabled",false);
            var blocked=sources.collect("carts",input.deepCopy());
            assertEquals(0,blocked.path("cardAttemptedIds").size());
            assertTrue(blocked.path("warnings").toString().contains("授权"));
            assertEquals(0,blocked.path("leads").size());
            var ids=input.putArray("cardCandidateIds");
            for(int n=0;n<41;n++) ids.add(Integer.toString(n));
            assertThrows(VideoSources.Unavailable.class,()->sources.collect("carts",input.deepCopy()));
            assertEquals(2,calls.get("/api/v1/douyin/app/v3/fetch_one_video_v2"));
        } finally { http.stop(0); }
    }

    @Test void sharedBudgetCoversWebHistoryAndNativeDuplicatesAndPreservesRanking() throws Exception {
        var http=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var calls=new ConcurrentHashMap<String,Integer>();
        http.createContext("/api/v1/douyin/app/v3/fetch_one_video_v2",exchange->{
            String id=exchange.getRequestURI().getQuery().substring("aweme_id=".length());
            calls.merge(id,1,Integer::sum);
            var api=JSON.createObjectNode();
            var detail=detail(id);
            if (id.equals("333")) detail.remove("anchor_info");
            if (id.equals("444")) detail.put("aweme_id","wrong");
            api.putObject("data").set("aweme_detail",detail);
            var bytes=JSON.writeValueAsBytes(api);
            exchange.sendResponseHeaders(200,bytes.length);
            try(var out=exchange.getResponseBody()){ out.write(bytes); }
        });
        http.start();
        try {
            var source=new DouyinSource(new Connection(true,"http://127.0.0.1:"+http.getAddress().getPort(),"fixture"));
            var t=task();
            t.putArray("cardCandidateIds").add("111").add("111").add("go-away");
            var report=JSON.createObjectNode();
            var hits=report.putArray("leads");
            hits.addObject().put("url",url("222")).put("title","公开线索").put("platform","抖音");
            hits.addObject().put("url",url("222")).put("likes",9000).put("platform","抖音");
            hits.addObject().put("url",url("333")).put("platform","抖音");
            DouyinDiscovery.enrich(source,t,report,"discovery",2);
            assertEquals(Map.of("111",1,"222",1),calls);
            assertEquals(2,report.path("rows").size());
            assertEquals("公开线索", report.at("/rows/0/title").asText());
            assertEquals(5310,report.at("/rows/0/likes").asInt());
            assertEquals(2,report.at("/rows/0/productCards").size());
            assertTrue(report.at("/rows/1/cardChecked").asBoolean());
            assertFalse(report.at("/leads/0/cardChecked").asBoolean());
            assertFalse(report.toString().contains("_media"));
            for(String stage:new String[]{"buyin","benchmarks"}) {
                var ranked=JSON.createObjectNode();
                var rows=ranked.putArray("rows");
                rows.addObject().put("url",url("333")).put("description","保留百应完整原文").put("gmv",7291);
                rows.addObject().put("url",url("222"));
                rows.addObject().put("url",url("444"));
                DouyinDiscovery.enrich(source,t,ranked,stage,3);
                assertEquals(url("333"),ranked.at("/rows/0/url").asText());
                assertEquals(7291,ranked.at("/rows/0/gmv").asInt());
                assertEquals("保留百应完整原文",ranked.at("/rows/0/description").asText());
                assertTrue(ranked.at("/rows/0/cardChecked").asBoolean());
                assertEquals(0,ranked.at("/rows/0/productCards").size());
                assertEquals(PID,ranked.at("/rows/1/productCards/0/productId").asText());
                assertFalse(ranked.at("/rows/2/cardChecked").asBoolean());
            }
        } finally { http.stop(0); }
    }
}
