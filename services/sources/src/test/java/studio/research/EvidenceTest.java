package studio.research;

import java.net.URI;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class EvidenceTest {
    @Test void identifiesTrackedDouyinProductWithoutPuttingTrackingInReports() {
        String title = "【双11】木柯诗高光腮红液双头多用液同色系氛围塑颜韩妆必备化妆品";
        String path = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3841911685371789724";
        String json = SourceServer.JSON.createObjectNode().put("title", title).put("sales", "平台值").toString();
        var raw = URI.create(path + "&goods_detail=" + SourceHttp.encode(SourceHttp.encode(json))
                             + "&buyin_track=" + "a".repeat(5707));
        var task = SourceServer.JSON.createObjectNode();
        assertEquals(URI.create(path), ProductPage.identify(task,raw));
        assertEquals(path, task.path("resolvedUrl").asText());
        assertEquals(title, task.path("productName").asText());
        assertFalse(task.has("category"));
        assertFalse(task.has("sales"));
        assertTrue(WebDiscovery.searchName(title).startsWith("木柯诗高光腮红液"));
        assertFalse(WebDiscovery.searchName(title).equals(title));
        task.put("productName","手工确认的商品名");
        ProductPage.identify(task,raw);
        assertEquals("手工确认的商品名", task.path("productName").asText());
        var malformed = SourceServer.JSON.createObjectNode();
        ProductPage.identify(malformed,URI.create(path + "&goods_detail=bogus"));
        assertFalse(malformed.has("productName"));
        assertEquals(path, malformed.path("resolvedUrl").asText());
        var unrelated = SourceServer.JSON.createObjectNode();
        ProductPage.identify(unrelated,URI.create(path.replace("jinritemai.com","example.org") + "&goods_detail=" + SourceHttp.encode(json)));
        assertFalse(unrelated.has("productName"));
    }

    @Test void doesNotInferNarrationFromOrientation() {
        assertEquals("", DouyinSource.format(1080,1920,40,""));
        assertEquals("竖屏极短视频", DouyinSource.format(540,960,15,""));
        assertEquals("横屏电子音", DouyinSource.format(960,540,20,"#电子音"));
        assertEquals("真人口播", DouyinSource.format(540,960,20,"#真人口播"));
        assertEquals("", DouyinSource.format(540,960,20,"#真人口播培训"));
        assertEquals("", DouyinSource.format(540,960,20,"#真人口播 #AI配音"));
    }

    @Test void requiresMeasuredDimensionsAndMillisecondsOrAnExactPublisherFormatTag() {
        var item=SourceServer.JSON.createObjectNode().put("aweme_id","1").put("duration",15_000);
        var video=item.putObject("video");
        video.putObject("play_addr").put("width",720).put("height",1280);
        assertEquals("竖屏极短视频",DouyinSource.normalize(item).path("format").asText());
        item.put("duration",15_001);
        assertFalse(DouyinSource.normalize(item).has("format"));
        item.putArray("text_extra").addObject().put("hashtag_name","电子音");
        var row=DouyinSource.normalize(item);
        assertEquals("竖屏电子音",row.path("format").asText());
        assertEquals(15_001,row.path("durationMs").asInt());
        assertFalse(row.has("likes"));
        item.putArray("images").addObject();
        assertFalse(DouyinSource.normalize(item).has("format"));
    }

    @Test void readsOnlyDeclaredCategoryNamesFromShareMetadataAndTheProductPage() {
        String url="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123&goods_detail=";
        var fromShare=SourceServer.JSON.createObjectNode().put("productName","运营已确认商品名");
        var goods=SourceServer.JSON.createObjectNode().put("title","商品名").put("category_name","面部彩妆");
        ProductPage.identify(fromShare,URI.create(url+SourceHttp.encode(SourceHttp.encode(goods.toString()))));
        assertEquals("面部彩妆",fromShare.path("category").asText());
        var fromPage=SourceServer.JSON.createObjectNode().put("productName","保留原品名");
        String html="<meta property='product:category' content='1234'><script type='application/ld+json'>"
           +"{\"@graph\":[{\"@type\":\"Article\",\"category\":\"频道\"},{\"@type\":\"Product\",\"category\":\"腮红液\"}]}</script>";
        ProductPage.metadata(fromPage,org.jsoup.Jsoup.parse(html));
        assertEquals("腮红液",fromPage.path("category").asText());
        assertEquals("保留原品名",fromPage.path("productName").asText());
        var absent=SourceServer.JSON.createObjectNode();
        ProductPage.metadata(absent,org.jsoup.Jsoup.parse("<title>腮红</title><a>腮红排行榜</a>"));
        assertFalse(absent.has("category"));
    }

    @Test void associatesTheExactProductCardAndPreservesTheCaption() throws Exception {
        var item = SourceServer.JSON.readTree("""
            {"aweme_id":"120","desc":"原始描述。\\n下一行 #真人口播",
             "anchor_info":{"extra":"[{\\"product_id\\":\\"88001\\"}]"},"statistics":{"digg_count":5000}}
            """);
        assertTrue(DouyinSource.matchesProduct(item,"88001"));
        assertFalse(DouyinSource.matchesProduct(item,"8800"));
        var row = DouyinSource.normalize(item);
        assertEquals("原始描述。\n下一行 #真人口播",row.get("description").asText());
        assertEquals(5000,row.get("likes").asInt());
        assertFalse(row.has("publishedAt"));
    }

    @Test void limitsVideoMetadataLookupsToPublisherVideoPages() {
        assertTrue(WebDiscovery.video("https://www.bilibili.com/video/BV1p"));
        assertTrue(WebDiscovery.video("https://www.youtube.com/watch?v=abc-123"));
        assertFalse(WebDiscovery.video("https://www.youtube.com/redirect?q=anything"));
        assertFalse(WebDiscovery.video("https://video.example.test/video/1234"));
        assertFalse(WebDiscovery.video("https://www.bilibili.com/video/1234"));
        assertFalse(WebDiscovery.video("https://www.youtube.com/explore/1234"));
        assertFalse(WebDiscovery.video("https://www.douyin.com/video/mall"));
        assertEquals("773",ProductPage.productId("https://haohuo.jinritemai.com/views/product/item2?id=773"));
    }

    @Test void fillsSlotsAcrossPlatformsAndSkipsMeasuredIneligibleVideos() {
        var one=SourceServer.JSON.createObjectNode().put("url","https://www.douyin.com/video/1");
        var two=SourceServer.JSON.createObjectNode().put("url","https://www.douyin.com/video/2");
        var three=SourceServer.JSON.createObjectNode().put("url","https://www.bilibili.com/video/BV3");
        var today=java.time.LocalDate.of(2026,12,2);
        var window=BenchmarkWindow.ending(today);
        assertEquals(java.util.List.of(one,three,two),SimilarVideos.diverse(java.util.List.of(one,two,three)));
        assertFalse(SimilarVideos.excluded(one,window));
        assertTrue(SimilarVideos.excluded(one.put("publishedAt",today.minusDays(90).toString()),window));
        assertFalse(SimilarVideos.excluded(one.put("publishedAt",today.minusDays(89).toString()),window));
        assertTrue(SimilarVideos.excluded(two.put("commerce",false),window));
    }
}
