package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import static studio.research.SourceServer.JSON;

final class VideoSources {
    static final class Unavailable extends Exception { Unavailable(String message) { super(message); } }
    ObjectNode collect(String kind, ObjectNode task) throws Exception {
        var overrides = task.remove("_connections");
        var douyin = new DouyinSource(Connection.read(overrides,"tikhub","TIKHUB_BASE_URL","https://api.tikhub.io","TIKHUB_API_KEY"));
        String product = task.path("productUrl").asText();
        String sourceUrl = product.isBlank() ? DouyinSource.searchPage(WebDiscovery.searchName(task.path("productName").asText())) : product;
        if (kind.equals("carts")) {
            var ids = task.path("cardCandidateIds");
            if (!ids.isArray() || ids.size()>40)
                throw new Unavailable("请提交至多 40 个待核验的抖音视频 ID。");
            for (var id: ids) if (!id.isTextual() || !id.asText().matches("[0-9]{1,32}"))
                throw new Unavailable("抖音视频 ID 必须为数字字符串。");
            String resolved = task.path("resolvedUrl").asText(task.path("resolvedProductUrl").asText(product));
            task.put("resolvedUrl",product);
            try {
                java.net.URI target = java.net.URI.create(resolved);
                if (ProductPage.allowed(target,ProductPage.SHOP_HOSTS)) ProductPage.identify(task,target);
            } catch (IllegalArgumentException ignored) { /* The original URL is still reported. */ }
        } else if (!product.isBlank() && !ProductCards.hasCompatibleResolvedProduct(task)) {
            String sharedVideo = ProductPage.resolve(task);
            if (!sharedVideo.isEmpty()) identifyVideoProduct(task, douyin, sharedVideo);
        }
        String resolvedProductUrl = task.path("resolvedUrl").asText(product);
        var result = JSON.createObjectNode().put("productUrl",product)
            .put("resolvedProductUrl",resolvedProductUrl)
            .put("productName",task.path("productName").asText()).put("category",task.path("category").asText());
        if (product.isBlank()) {
            result.remove("productUrl");
        }
        if (resolvedProductUrl.isBlank()) {
            result.remove("resolvedProductUrl");
        }
        result.putArray("rows");
        switch (kind) {
            case "carts" -> result.put("sourceUrl",sourceUrl);
            case "discovery", "benchmarks" -> {
                boolean benchmarks=kind.equals("benchmarks");
                result.put("sourceUrl",benchmarks ? result.path("resolvedProductUrl").asText(sourceUrl) : sourceUrl);
                if (benchmarks) {
                    if (task.path("query").asText().isBlank()) throw new Unavailable("请先确认商品主卖点与品类。");
                    result.put("query",task.path("query").asText());
                }
                douyin.search(task,result,benchmarks);
                if (product.isBlank()) {
                    for (var receipt : result.path("searches")) {
                        if (receipt.path("candidates").isNumber() && !receipt.path("searchUrl").asText().isBlank()) {
                            result.put("sourceUrl",receipt.path("searchUrl").asText());
                            break;
                        }
                    }
                }
                if (benchmarks) result.put("sourceUrl",result.path("resolvedProductUrl").asText(sourceUrl));
            }
            case "buyin" -> {
                var report = MediaBridge.run("buyin",task,85);
                result.put("sourceUrl",report.path("sourceUrl").asText());
                report.path("rows").forEach(result.withArray("rows")::add);
            }
            default -> throw new Unavailable("未知的采集阶段。");
        }
        int budget;
        try {
            budget = Math.max(0, Integer.parseInt(SourceHttp.env("TIKHUB_DETAIL_BUDGET", "12").strip()));
        } catch (NumberFormatException ignored) {
            budget = 12;
        }
        DouyinDiscovery.enrich(douyin,task,result,kind,budget);
        if (kind.equals("benchmarks")) SimilarVideos.select(task,result);
        if (kind.equals("discovery")) {
            if (result.withArray("rows").isEmpty() && result.withArray("leads").isEmpty())
                result.withArray("warnings").add("没有取得可核验的商品视频。请核对商品名、平台连接，或导入来源数据。");
            if (!result.withArray("leads").isEmpty())
                result.withArray("warnings").add("部分搜索结果需要补充商品卡、视频形式、日期或点赞证据。");
        }
        return result;
    }

    private static void identifyVideoProduct(ObjectNode task, DouyinSource source, String videoId) throws Exception {
        String retry = "这个链接打开的是抖音视频，暂时无法核对小黄车。请粘贴商品详情链接，或稍后重试。";
        JsonNode detail;
        try {
            detail = source.detail(videoId);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw interrupted;
        } catch (Exception unavailable) {
            throw new Unavailable(retry);
        }
        if (!videoId.equals(detail.path("aweme_id").asText())) throw new Unavailable(retry);
        JsonNode product = null;
        for (var card : ProductCards.read(detail, "")) {
            if (product != null && !product.path("productId").equals(card.path("productId"))) {
                throw new Unavailable("这条抖音视频挂有多个商品。请打开小黄车里要研究的商品，再粘贴商品详情链接。");
            }
            if (product == null || product.path("title").asText().isBlank()) product = card;
        }
        if (product == null) {
            throw new Unavailable("这个链接打开的是抖音视频，数据源未返回可核对的小黄车商品。请从抖音商城或小黄车打开商品详情，再复制链接。");
        }
        task.put("resolvedUrl", product.path("url").asText());
        if (task.path("productName").asText().isBlank()) task.put("productName", product.path("title").asText());
    }
}
