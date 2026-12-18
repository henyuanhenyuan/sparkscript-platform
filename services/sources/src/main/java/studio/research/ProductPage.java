package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.List;
import java.util.regex.Pattern;
import com.fasterxml.jackson.databind.JsonNode;
import org.jsoup.Jsoup;
import org.jsoup.nodes.Document;

final class ProductPage {
    static final List<String> SHOP_HOSTS = List.of("douyin.com","jinritemai.com","jd.com","tmall.com","taobao.com","yangkeduo.com");
    private static final List<String> VIDEO_HOSTS = List.of("douyin.com", "iesdouyin.com");
    private static final Pattern VIDEO_PATH = Pattern.compile("/(?:share/)?video/([0-9]{1,32})/?");
    private static final Pattern PRODUCT_ID = Pattern.compile("(?:[?&](?:product_id|productId|id)=|/(?:product|item|goods)/)(\\d+)(?=[^0-9]|$)");

    static boolean allowed(URI uri, List<String> domains) {
        String host = uri.getHost();
        return "https".equalsIgnoreCase(uri.getScheme()) && host != null && uri.getUserInfo() == null
            && (uri.getPort() == -1 || uri.getPort() == 443)
            && domains.stream().anyMatch(domain -> host.equalsIgnoreCase(domain) || host.toLowerCase(java.util.Locale.ROOT).endsWith("." + domain));
    }

    static String productId(String url) {
        var match = PRODUCT_ID.matcher(url);
        return match.find() ? match.group(1) : "";
    }

    static String sharedVideoId(URI uri) {
        if (!allowed(uri, VIDEO_HOSTS)) return "";
        var match = VIDEO_PATH.matcher(uri.getPath());
        return match.matches() ? match.group(1) : "";
    }

    private static String decode(String value) {
        return URLDecoder.decode(value, StandardCharsets.UTF_8);
    }

    private static void fill(ObjectNode task, String field, String value, int max) {
        if (!task.path(field).asText().isBlank() || value == null) return;
        value = value.strip();
        int size = value.codePointCount(0, value.length());
        if (size > 0) task.put(field, value.substring(0, value.offsetByCodePoints(0, Math.min(size, max))));
    }

    private static void category(ObjectNode task,String value) {
        if (value==null || value.isBlank() || value.strip().matches("[0-9\\s,/._>-]+")) return;
        fill(task,"category",value,100);
    }

    private static void declaredCategory(ObjectNode task,JsonNode goods) {
        for (String key : List.of("leaf_category_name","leafCategoryName","category_name","categoryName","category")) {
            var field=goods.path(key);
            if (field.isTextual()) category(task,field.textValue());
            else if (field.isObject() && field.path("name").isTextual()) category(task,field.path("name").textValue());
        }
    }

    private static void structuredProduct(ObjectNode task,JsonNode node,int depth) {
        if (node==null || depth>4 || !task.path("category").asText().isBlank()) return;
        if (node.isArray()) { node.forEach(child -> structuredProduct(task,child,depth+1)); return; }
        if (!node.isObject()) return;
        var type=node.path("@type");
        boolean product=type.asText().equals("Product") || type.asText().equals("https://schema.org/Product")
            || type.isArray() && java.util.stream.StreamSupport.stream(type.spliterator(),false)
                .anyMatch(value -> value.asText().equals("Product"));
        if (product) declaredCategory(task,node);
        if (node.has("@graph")) structuredProduct(task,node.get("@graph"),depth+1);
        if (node.has("mainEntity")) structuredProduct(task,node.get("mainEntity"),depth+1);
    }

    static void metadata(ObjectNode task,Document doc) {
        var title=doc.selectFirst("meta[property=og:title],meta[itemprop=name]");
        if (title!=null) fill(task,"productName",title.attr("content"),160);
        for (var field:doc.select("meta[property=product:category],meta[itemprop=category]"))
            category(task,field.attr("content"));
        if (!task.path("category").asText().isBlank()) return;
        for (var script:doc.select("script[type=application/ld+json]")) {
            try { structuredProduct(task,SourceServer.JSON.readTree(script.data()),0); }
            catch (java.io.IOException ignored) { /* Independent schema blocks can still provide a category. */ }
        }
    }

    // These Douyin storefront routes identify a SKU by the numeric id alone.
    // The shared trade-detail page also embeds a URL-encoded JSON title.
    static URI identify(ObjectNode task, URI uri) {
        if (!allowed(uri, SHOP_HOSTS)) return uri;
        String query = uri.getRawQuery();
        boolean tradePage = uri.getHost().equalsIgnoreCase("haohuo.jinritemai.com")
            && List.of("/ecommerce/trade/detail/index.html", "/views/product/item2").contains(uri.getPath());
        if (tradePage && query != null && query.length() <= 65536) {
            String id = null, detail = null;
            boolean ambiguous = false;
            for (String part : query.split("&")) {
                int equals = part.indexOf('=');
                if (equals < 0) continue;
                String key = part.substring(0, equals);
                String value = part.substring(equals + 1);
                if (key.equals("id")) {
                    if (!value.matches("[0-9]{1,32}") || id != null && !id.equals(value)) ambiguous = true;
                    id = value;
                }
                if (key.equals("goods_detail")) detail = value;
            }
            if (id != null && !ambiguous) {
                URI canonical = URI.create("https://haohuo.jinritemai.com" + uri.getPath() + "?id=" + id);
                task.put("resolvedUrl", canonical.toString());
                if (detail != null) {
                    try {
                        String json = decode(detail).strip();
                        if (json.startsWith("%")) json = decode(json).strip();
                        var goods = SourceServer.JSON.readTree(json);
                        if (goods != null && goods.path("title").isTextual())
                            fill(task, "productName", goods.get("title").textValue(), 160);
                        if (goods!=null && goods.isObject()) declaredCategory(task,goods);
                    } catch (java.io.IOException | IllegalArgumentException ignored) {
                        // The stable product id is still usable without optional share metadata.
                    }
                }
                return canonical;
            }
        }
        if (uri.toASCIIString().length() <= 2083) task.put("resolvedUrl", uri.toASCIIString());
        return uri;
    }

    // Only fetch known shopping sites. A video address supplies a work ID for the authorized detail API.
    static String resolve(ObjectNode task) {
        String raw = task.path("productUrl").asText();
        task.put("resolvedUrl", raw);
        try {
            URI uri = URI.create(raw);
            for (int n = 0; n < 4; n++) {
                String video = sharedVideoId(uri);
                if (!video.isEmpty()) return video;
                if (!allowed(uri, SHOP_HOSTS)) break;
                uri = identify(task, uri);
                if (!task.path("productName").asText().isBlank() && !task.path("category").asText().isBlank()
                      && !productId(uri.toString()).isEmpty()) return "";
                var req = HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(4)).GET().build();
                var res = SourceHttp.CLIENT.send(req, HttpResponse.BodyHandlers.ofInputStream());
                try (var in = res.body()) {
                    if (res.statusCode() >= 300 && res.statusCode() < 400) {
                        uri = uri.resolve(res.headers().firstValue("location").orElseThrow());
                        continue;
                    }
                    if (res.statusCode() != 200) return "";
                    var doc = Jsoup.parse(new java.io.ByteArrayInputStream(in.readNBytes(750000)), null, uri.toString());
                    metadata(task,doc);
                    return "";
                }
            }
        } catch (Exception ignored) { /* Search can still use the supplied link. */ }
        return "";
    }
}
