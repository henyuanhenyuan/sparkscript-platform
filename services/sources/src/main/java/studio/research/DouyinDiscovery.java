package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;
import static studio.research.SourceServer.JSON;

final class DouyinDiscovery {
    private static final Pattern VIDEO = Pattern.compile("^/video/([0-9]{1,32})/?$");

    static boolean inWindow(JsonNode row,JsonNode task) {
        String date = row.path("publishedAt").asText();
        if (date.isEmpty()) return true;
        String start = task.path("windowStart").asText();
        String end = task.path("windowEnd").asText();
        return (start.isEmpty() || date.compareTo(start) >= 0)
            && (end.isEmpty() || date.compareTo(end) <= 0);
    }

    static String videoId(JsonNode row) {
        try {
            URI uri = URI.create(row.path("url").asText());
            if (!ProductPage.allowed(uri,List.of("douyin.com"))) return "";
            var path = VIDEO.matcher(uri.getPath());
            return path.matches() ? path.group(1) : "";
        } catch (IllegalArgumentException ignored) { return ""; }
    }

    private static void combine(ObjectNode target, JsonNode source) {
        // Preserve search/report metadata unless an authoritative detail fills a gap.
        source.properties().forEach(field -> {
            String key = field.getKey();
            JsonNode value = field.getValue();
            if (key.equals("cardChecked")) {
                if (value.asBoolean()) target.put(key,true);
            } else if (key.equals("productCards")) {
                var known = new LinkedHashSet<String>();
                var cards = target.withArray(key);
                cards.forEach(c -> known.add(c.path("productId").asText()+"/"+c.path("promotionId").asText()));
                value.forEach(c -> { if (known.add(c.path("productId").asText()+"/"+c.path("promotionId").asText())) cards.add(c); });
            } else if (!target.hasNonNull(key) || target.path(key).isTextual() && target.path(key).asText().isBlank()
                       || key.equals("title") && target.path(key).asText().equals("抖音视频 " + videoId(target))) {
                target.set(key,value);
            }
        });
    }

    private static List<String> alternating(List<List<String>> queues,int budget) {
        var ordered = new LinkedHashSet<String>();
        int longest=queues.stream().mapToInt(List::size).max().orElse(0);
        for (int n=0; n<longest && ordered.size()<budget; n++) {
            for (var queue:queues) if (n<queue.size() && ordered.size()<budget) ordered.add(queue.get(n));
        }
        return List.copyOf(ordered);
    }

    static void enrich(DouyinSource source, ObjectNode task, ObjectNode report, String stage, int budget) throws Exception {
        boolean discovery = stage.equals("discovery");
        boolean carts = stage.equals("carts");
        String product = ProductCards.requestedId(task);
        var videos = new LinkedHashMap<String,ObjectNode>();
        var otherRows = JSON.createArrayNode();
        var otherLeads = JSON.createArrayNode();
        for (String field : List.of("rows","leads")) {
            for (var value: report.path(field)) {
                var row = (ObjectNode)value;
                String id = videoId(row);
                if (id.isEmpty()) {
                    row.withArray("productCards");
                    if (!row.has("cardChecked")) row.put("cardChecked", false);
                    (field.equals("rows") ? otherRows : otherLeads).add(row);
                } else {
                    if (!videos.containsKey(id)) videos.put(id,row.deepCopy());
                    else combine(videos.get(id),row);
                }
            }
        }
        var existing = new LinkedHashSet<>(videos.keySet());
        var formats = new LinkedHashSet<String>();
        if (discovery) for (var candidate:task.path("formatCandidateIds")) {
            String id=candidate.asText();
            if (!id.matches("[0-9]{1,32}") || formats.size()>=40) continue;
            var row=videos.computeIfAbsent(id,key->JSON.createObjectNode().put("id",key)
                .put("url","https://www.douyin.com/video/"+key).put("platform","抖音"));
            if (!row.has("format") && !row.path("isPhotoPost").asBoolean()) formats.add(id);
        }
        if (discovery) existing.stream().filter(id -> matched(videos.get(id)) && !videos.get(id).has("format")
            && !videos.get(id).path("isPhotoPost").asBoolean()).forEach(formats::add);
        var prior = new LinkedHashSet<String>();
        if (discovery || carts) for (var value: task.path("cardCandidateIds")) {
            String id = value.asText();
            if (!id.matches("[0-9]{1,32}") || prior.size()>=40) continue;
            var row = videos.computeIfAbsent(id,key -> JSON.createObjectNode().put("id",key)
                .put("url","https://www.douyin.com/video/"+key).put("platform","抖音"));
            if (!row.path("cardChecked").asBoolean()) prior.add(id);
        }
        var fresh = existing.stream().filter(id -> !videos.get(id).path("cardChecked").asBoolean()
            || stage.equals("buyin") && videos.get(id).path("description").asText().isBlank()).toList();
        if (discovery) {
            fresh = fresh.stream().sorted(Comparator.comparing((String id) -> !videos.get(id).has("format"))
                .thenComparing(id -> videos.get(id).path("likes").asLong(-1) < 5000)).toList();
        }
        var order = alternating(List.of(List.copyOf(formats),List.copyOf(prior),fresh),Math.clamp(budget,0,40));
        if (stage.equals("benchmarks") && task.path("requireProductLinks").asBoolean()) {
            var preferred = new LinkedHashSet<String>();
            task.path("cartVideoIds").forEach(value -> {
                String id = value.asText();
                if (existing.contains(id) && !videos.get(id).path("cardChecked").asBoolean()) preferred.add(id);
            });
            preferred.addAll(fresh);
            order = preferred.stream().limit(Math.clamp(budget,0,40)).toList();
        }
        var attempted = java.util.concurrent.ConcurrentHashMap.<String>newKeySet();
        int unavailable = 0;
        if (source.authorized() && !order.isEmpty()) {
            var jobs = new ArrayList<Callable<JsonNode>>();
            for (String id: order) jobs.add(() -> { attempted.add(id); return source.detail(id); });
            try (var pool = Executors.newFixedThreadPool(4,Thread.ofVirtual().factory())) {
                var futures = pool.invokeAll(jobs,55,TimeUnit.SECONDS);
                for (int i=0;i<order.size();i++) {
                    String id = order.get(i);
                    try {
                        var detail = futures.get(i).get();
                        if (!id.equals(detail.path("aweme_id").asText())) { unavailable++; continue; }
                        var row = videos.get(id);
                        var facts = DouyinSource.normalize(detail);
                        combine(row, facts);
                        if (facts.has("likes")) row.set("likes", facts.get("likes"));
                        if (row.path("isPhotoPost").asBoolean()) { row.remove("format"); row.remove("formatEvidence"); }
                        DouyinSource.attachAnchor(detail,product,row,true);
                    } catch (java.util.concurrent.ExecutionException | java.util.concurrent.CancellationException ex) {
                        unavailable++;
                    }
                }
            }
        }
        if (unavailable>0) report.withArray("warnings").add(unavailable+" 条抖音详情未返回对应作品，可在后续采集重查。");
        if (discovery) {
            var formatAttempts = report.putArray("formatAttemptedIds");
            order.stream().filter(formats::contains).filter(attempted::contains).forEach(formatAttempts::add);
        }
        if (!source.authorized() && !order.isEmpty() && !discovery)
            report.withArray("warnings").add("未配置 TikHub 授权，部分抖音视频商品卡尚未核验。");
        if (carts) {
            var attemptedIds=report.putArray("cardAttemptedIds");
            order.stream().filter(attempted::contains).forEach(attemptedIds::add);
            if (prior.isEmpty()) report.withArray("warnings").add("本批没有待核验的视频 ID。");
            else if (budget<=0) report.withArray("warnings").add("TikHub 详情补查额度为 0，未查询视频。");
            else if (source.authorized() && prior.size()>attempted.size())
                report.withArray("warnings").add("本批仍有待核验的视频，可继续补查。");
            if (product.isEmpty() && !prior.isEmpty())
                report.withArray("warnings").add("尚未取得该商品的抖音商品 ID，已发现的商品卡需核对是否同款。");
        }
        // A failing optional format classifier must never discard a previously verified anchor.
        if (discovery && !SourceHttp.env("MEDIA_MODEL_NAME","").isBlank()) {
            var jobs = new ArrayList<Callable<String>>();
            var targets = new ArrayList<ObjectNode>();
            for (var row: videos.values().stream().sorted(java.util.Comparator.comparing(row -> !matched(row))).toList()) {
                if (row.has("format") || row.path("isPhotoPost").asBoolean() || !row.has("_media") || row.path("productCards").isEmpty() || !inWindow(row,task)) continue;
                targets.add(row);
                jobs.add(() -> MediaBridge.run("classify",(ObjectNode)row.get("_media"),47).path("format").asText());
            }
            try (var pool = Executors.newFixedThreadPool(4,Thread.ofVirtual().factory())) {
                var futures = pool.invokeAll(jobs,50,TimeUnit.SECONDS);
                for (int i=0;i<targets.size();i++) try {
                    String format = futures.get(i).get();
                    if (!format.isBlank()) targets.get(i).put("format",format).put("formatEvidence","媒体画面和原声音轨");
                } catch (java.util.concurrent.ExecutionException | java.util.concurrent.CancellationException ignored) { }
            }
        }
        report.set("rows",otherRows);
        report.set("leads",otherLeads);
        int unclassified=0;
        for (var entry: videos.entrySet()) {
            var row = entry.getValue();
            if (!existing.contains(entry.getKey()) && !row.path("cardChecked").asBoolean()) continue;
            row.remove("_media");
            row.withArray("productCards");
            if (!row.has("cardChecked")) row.put("cardChecked",false);
            boolean eligible = true;
            if (!row.path("productCards").isEmpty() && stage.equals("benchmarks"))
                row.put("commerce",true).put("productEvidenceUrl",row.path("url").asText());
            if (discovery || carts) {
                if (matched(row)) {
                    String matchedUrl = task.path("productUrl").asText();
                    if (matchedUrl.isBlank()) matchedUrl = task.path("resolvedUrl").asText();
                    if (matchedUrl.isBlank()) {
                        for (var card : row.path("productCards")) {
                            if (card.path("matched").asBoolean() && !card.path("url").asText().isBlank()) {
                                matchedUrl = card.path("url").asText();
                                break;
                            }
                        }
                    }
                    row.put("commerce",true).put("productUrl",matchedUrl);
                }
                eligible = row.path("commerce").asBoolean() && inWindow(row,task)
                    && row.has("format") && row.has("publishedAt") && row.has("likes");
                if (discovery && matched(row) && inWindow(row,task) && !row.has("format") && !row.path("isPhotoPost").asBoolean()) unclassified++;
                if (!matched(row) && !row.path("productCards").isEmpty() && !row.path("commerce").asBoolean())
                    row.put("commerce",true).put("productUrl",row.at("/productCards/0/url").asText());
            }
            (eligible ? otherRows : otherLeads).add(row);
        }
        if (unclassified>0) report.withArray("warnings").add("本次有 "+unclassified+" 条同款挂车作品尚缺可确认的视频形式，请在任务内按实际画面和声音复核。");
    }

    private static boolean matched(JsonNode row) {
        return row.path("productCards").findValues("matched").stream().anyMatch(JsonNode::asBoolean);
    }
}
