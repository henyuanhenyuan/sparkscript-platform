package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import java.net.URI;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import static studio.research.SourceServer.JSON;

final class ProductCards {
    static boolean hasCompatibleResolvedProduct(JsonNode task) {
        if (!task.hasNonNull("resolvedUrl")) return false;
        String id = requestedId(task);
        String original = task.path("productUrl").asText();
        try {
            URI submitted = URI.create(original);
            if (id.isEmpty()) return false;
            if (!ProductPage.sharedVideoId(submitted).isEmpty()) return true;
            if (!ProductPage.allowed(submitted,List.of("douyin.com","jinritemai.com"))) return false;
            String originalId = ProductPage.productId(original);
            return originalId.isEmpty() || id.equals(originalId);
        } catch (IllegalArgumentException invalidUrl) {
            return false;
        }
    }

    static String requestedId(JsonNode task) {
        String link = task.path("resolvedUrl").asText(task.path("resolvedProductUrl").asText(task.path("productUrl").asText()));
        try {
            if (ProductPage.allowed(URI.create(link), List.of("douyin.com","jinritemai.com"))) return ProductPage.productId(link);
        } catch (IllegalArgumentException ignored) { }
        return "";
    }

    static ArrayNode read(JsonNode video, String requested) {
        var cards = JSON.createArrayNode();
        var seen = new LinkedHashSet<String>();
        collect(decoded(video.at("/anchor_info/extra")), requested, cards, seen, 0);
        String work = video.path("aweme_id").asText("");
        JsonNode common = video.path("common_anchor");
        if (!work.matches("[0-9]{1,32}") || !common.isObject() || !sameWork(common, work)) return cards;
        collectCommonAnchor(common.path("basic_info"), work, requested, cards, seen);
        JsonNode scenes = common.path("anchor_scene_info_list");
        if (scenes.isArray()) {
            for (JsonNode scene : scenes) collectCommonAnchor(scene, work, requested, cards, seen);
        }
        return cards;
    }

    private static JsonNode decoded(JsonNode value) {
        if (!value.isTextual()) return value;
        if (value.textValue().length() > 262144) return null;
        try { return JSON.readTree(value.textValue()); }
        catch (java.io.IOException invalidExtra) { return null; }
    }

    private static boolean sameWork(JsonNode node, String work) {
        return !node.hasNonNull("aweme_id") || work.equals(node.path("aweme_id").asText());
    }

    private static void collectCommonAnchor(JsonNode anchor, String work, String requested, ArrayNode cards, Set<String> seen) {
        if (!anchor.isObject() || !sameWork(anchor, work) || cards.size() >= 100) return;
        JsonNode products = decoded(anchor.path("extra"));
        if (products == null || !products.isArray()) return;
        // Native commerce anchors carry both identifiers directly on the attached entry.
        for (JsonNode entry : products) {
            if (cards.size() >= 100) break;
            if (sameWork(entry, work) && entry.path("promotion_id").asText("").matches("[0-9]{1,32}"))
                addCard(entry, requested, cards, seen);
        }
    }

    private static void collect(JsonNode node, String requested, ArrayNode cards, Set<String> seen, int depth) {
        if (node == null || depth > 6 || cards.size() >= 100) return;
        if (node.isArray()) {
            for (var entry : node) collect(entry,requested,cards,seen,depth+1);
            return;
        }
        if (!node.isObject()) return;
        addCard(node, requested, cards, seen);
        for (String key : List.of("product","products","product_info","product_list","goods_list","items"))
            if (node.has(key)) collect(node.get(key),requested,cards,seen,depth+1);
    }

    private static void addCard(JsonNode node, String requested, ArrayNode cards, Set<String> seen) {
        String product = node.path("product_id").asText("");
        String promotion = node.path("promotion_id").asText("");
        if (!promotion.matches("[0-9]{1,32}")) promotion = "";
        if (product.matches("[0-9]{1,32}") && seen.add(product + "/" + promotion)) {
            String title = "";
            for (String field : List.of("product_title","product_name","goods_name","goods_title","title")) {
                if (node.path(field).isTextual() && !node.get(field).textValue().isBlank()) {
                    title = node.get(field).textValue().strip();
                    break;
                }
            }
            var card = cards.addObject().put("source","video_anchor").put("productId",product)
                .put("url","https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + product)
                .put("title",title.substring(0, title.offsetByCodePoints(0,Math.min(160,title.codePointCount(0,title.length())))))
                .put("matched",product.equals(requested));
            if (!promotion.isEmpty()) card.put("promotionId",promotion);
        }
    }
}
