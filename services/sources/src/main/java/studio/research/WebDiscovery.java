package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import static studio.research.SourceServer.JSON;

final class WebDiscovery {
    private final Connection connection;
    WebDiscovery(Connection connection) { this.connection = connection; }
    private static final List<String> VIDEO_HOSTS = List.of("youtube.com","youtu.be","bilibili.com","kuaishou.com","xiaohongshu.com","douyin.com");

    static boolean video(String url) {
        try {
            URI uri = URI.create(url);
            if (!ProductPage.allowed(uri, VIDEO_HOSTS)) return false;
            String path = uri.getPath();
            return switch (SimilarVideos.platform(url)) {
                case "douyin.com" -> path.matches("/video/[0-9]{1,32}/?");
                case "bilibili.com" -> path.matches("/video/(?:BV[0-9A-Za-z]+|av[0-9]+)/?");
                case "kuaishou.com" -> path.matches("/short-video/[\\w-]+/?");
                case "xiaohongshu.com" -> path.matches("/(?:explore|discovery/item)/[\\w-]+/?");
                case "youtube.com" -> uri.getHost().equalsIgnoreCase("youtu.be") ? path.matches("/[\\w-]+/?")
                    : path.matches("/shorts/[\\w-]+/?") || path.equals("/watch") && uri.getQuery()!=null && uri.getQuery().matches("(?:.*&)?v=[\\w-]+(?:&.*)?");
                default -> false;
            };
        } catch (IllegalArgumentException e) { return false; }
    }

    void search(ObjectNode task, ObjectNode result) throws Exception {
        collect(task,result,false);
    }

    void benchmarks(ObjectNode task, ObjectNode result) throws Exception {
        collect(task,result,true);
    }

    private void collect(ObjectNode task, ObjectNode result, boolean benchmarks) throws Exception {
        if (!connection.enabled()) throw new VideoSources.Unavailable("跨平台搜索已在接口设置中停用。");
        String base = connection.baseUrl().replaceAll("/+$", "");
        String name = task.path("productName").asText();
        String link = task.path("resolvedUrl").asText(task.path("productUrl").asText());
        String term = searchName(name);
        List<String> queries = name.isBlank() ? List.of(link)
            : term.equals(name) ? List.of(name, link) : List.of(term, name, link);
        String goal=task.path("query").asText();
        if (benchmarks) queries=List.of((term+" "+goal).strip(),goal+" 视频");
        var candidates = new LinkedHashMap<String,ObjectNode>();
        if (base.isEmpty()) {
            var input = task.deepCopy().put("searchName",term).put("benchmarkSearch",benchmarks);
            var response = MediaBridge.run("websearch",input,30);
            if (response.path("searchSucceeded").asBoolean()) result.put("searchSucceeded",true);
            for (var hit : response.path("hits")) add(candidates,hit,"");
            response.path("warnings").forEach(result.withArray("warnings")::add);
            response.path("searches").forEach(result.withArray("searches")::add);
        } else for (String query : queries) {
            var observed = new LinkedHashSet<String>();
            boolean completedPage = false;
            boolean failed = false;
            try {
              for (int page = 1; page <= 2; page++) {
                var json = SourceHttp.json(base + "/search?format=json&categories=videos,general&language=zh-CN&q="
                    + SourceHttp.encode(query) + "&pageno=" + page, connection.token(), null, "跨平台搜索");
                if (!json.path("results").isArray()) throw new VideoSources.Unavailable("跨平台搜索未返回有效结果列表。");
                if (!json.path("unresponsive_engines").isEmpty()) failed = true;
                if (!json.path("results").isEmpty() || json.path("unresponsive_engines").isEmpty()) {
                    result.put("searchSucceeded",true);
                    completedPage = true;
                }
                if (json.path("results").isEmpty()) break;
                for (var hit : json.path("results")) {
                    String url = hit.path("url").asText();
                    if (video(url) && url.length() <= 2083) observed.add(url);
                    add(candidates,hit,query);
                }
              }
            } catch (Exception exc) {
                failed = true;
            }
            if (failed) {
                result.withArray("warnings").add("跨平台搜索未完成所有查询，已保留已取得的视频候选。");
            }
            if (benchmarks) {
                var receipt = result.withArray("searches").addObject().put("query",goal).put("searchQuery",query)
                    .put("provider","SearXNG").put("observedOn",LocalDate.now(ZoneId.of("Asia/Shanghai")).toString());
                if (completedPage) {
                    receipt.put("status",failed ? "partial" : "completed").put("candidates",observed.size());
                    var urls = receipt.putArray("candidateUrls");
                    observed.stream().limit(200).forEach(urls::add);
                } else {
                    receipt.put("status","failed").putNull("candidates");
                }
            }
        }
        var request = task.deepCopy().put("benchmarkSearch",benchmarks);
        if (benchmarks) {
            candidates.values().forEach(row -> row.put("query",goal));
            BilibiliDates.verify(candidates,result,task.path("candidateCount").asInt(10),BenchmarkWindow.from(task));
        }
        var hits = request.putArray("hits");
        int metadataLimit=benchmarks ? Math.clamp(task.path("candidateCount").asInt(10)*2,20,100) : 40;
        SimilarVideos.diverse(candidates.values()).stream().limit(metadataLimit).forEach(hits::add);
        if (!hits.isEmpty()) {
            try {
                var verified = MediaBridge.run("metadata",request,65);
                if (verified.path("partial").asBoolean())
                    result.withArray("warnings").add("部分候选的视频元数据核验超时，未核验的候选已保留。");
                for (var row : verified.path("rows")) {
                    var observed=(ObjectNode)row;
                    var original=candidates.get(row.path("url").asText());
                    if (original!=null && original.has("publicationEvidenceUrl"))
                        observed.put("publishedAt",original.path("publishedAt").asText()).set("publicationEvidenceUrl",original.get("publicationEvidenceUrl"));
                    boolean lead=observed.path("_leadOnly").asBoolean(false);
                    observed.remove("_leadOnly");
                    result.withArray(lead ? "leads" : "rows").add(observed);
                    candidates.remove(row.path("url").asText());
                }
            } finally {
                candidates.values().stream().limit(benchmarks ? 400 : 100)
                    .forEach(result.withArray(benchmarks ? "rows" : "leads")::add);
            }
        }
    }

    static String searchName(String title) {
        String term = title.strip().replaceFirst("^【(?:双(?:11|12|十一|十二)|618|年货节)[^】]{0,8}】\\s*", "");
        if (term.isBlank()) return title.strip();
        // Keep a literal leading excerpt of long Chinese storefront titles for a broader search.
        return term.substring(0, term.offsetByCodePoints(0, Math.min(16, term.codePointCount(0, term.length())))).strip();
    }

    private static void add(java.util.Map<String,ObjectNode> candidates, com.fasterxml.jackson.databind.JsonNode hit,String fallbackQuery) {
        String url = hit.path("url").asText();
        if (!video(url) || url.length() > 2083) return;
        String title = hit.path("title").asText();
        if (title.length() > 4096) title = title.substring(0,4096);
        var row=JSON.createObjectNode().put("url",url).put("sourceUrl",url).put("title",title).put("platform",URI.create(url).getHost());
        String query=hit.path("searchQuery").asText(fallbackQuery);
        if (!query.isBlank()) row.put("searchQuery",query);
        String snippet=hit.path("searchSnippet").asText(hit.path("content").asText());
        if (!snippet.isBlank()) row.put("searchSnippet",snippet.substring(0,Math.min(snippet.length(),800)));
        if (hit.path("searchUrl").isTextual()) row.set("searchUrl",hit.get("searchUrl"));
        row.put("searchProvider",hit.path("searchProvider").asText("SearXNG"));
        candidates.putIfAbsent(url,row);
    }
}
