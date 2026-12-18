package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.Comparator;
import java.util.regex.Pattern;
import static studio.research.SourceServer.JSON;

final class DouyinSource {
    private static final Pattern FORMAT_TAG = Pattern.compile("#(真人口播|电子音|AI配音)(?![\\p{L}\\p{N}_])");
    private final String token;
    private final String base;

    DouyinSource(Connection connection) {
        token = connection.enabled() ? connection.token() : "";
        base = connection.baseUrl().replaceAll("/+$", "");
    }

    JsonNode detail(String id) throws Exception {
        if (token.isBlank() || !id.matches("\\d+")) return JSON.nullNode();
        return SourceHttp.json(base + "/api/v1/douyin/app/v3/fetch_one_video_v2?aweme_id=" + id, token, null, "抖音视频详情").at("/data/aweme_detail");
    }

    boolean authorized() { return !token.isBlank(); }

    void search(ObjectNode task, ObjectNode result, boolean benchmarks) throws Exception {
        if (token.isBlank()) throw new VideoSources.Unavailable("抖音搜索需要配置 TikHub 授权。");
        if (benchmarks) {
            searchBenchmarks(task, result);
            return;
        }
        String name = WebDiscovery.searchName(task.path("productName").asText());
        String keyword = name.isBlank() ? task.path("resolvedUrl").asText(task.path("productUrl").asText()) : name;
        if (name.codePointCount(0,name.length()) >= 10) {
            try {
                String compact = MediaBridge.run("productterms",JSON.createObjectNode().put("title",name),8).path("keyword").asText();
                if (!compact.isBlank()) keyword = compact;
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw e;
            } catch (Exception e) {
                result.withArray("warnings").add("抖音商品检索未取得分词结果，本轮已使用去除活动标签后的商品名。");
            }
        }
        var queries = new LinkedHashSet<String>();
        queries.add(keyword);
        if (!name.isBlank()) queries.add(name);
        String category = task.path("category").asText();
        if (!category.isBlank()) queries.add(category);
        task.path("relatedCategories").forEach(term -> {
            if (queries.size() < 6 && !term.asText().isBlank()) queries.add(term.asText());
        });
        var seen = new HashSet<String>();
        String productId = ProductCards.requestedId(task);
        var today = LocalDate.now(ZoneId.of("Asia/Shanghai"));
        int count = 0;
        int queryIndex = 0;
        for (String query : queries) {
            if (count >= 100) break;
            var queryIds = new LinkedHashSet<String>();
            boolean succeeded = false;
            boolean failed = false;
            int pageBudget = 10 / queries.size() + (queryIndex++ < 10 % queries.size() ? 1 : 0);
            // V1 has no 90-day option. Request 180 days and apply the task's exact calendar window locally.
            var request = JSON.createObjectNode().put("keyword",query).put("cursor",0).put("sort_type","0")
                .put("publish_time","180").put("filter_duration","0").put("content_type","1").put("search_id","").put("backtrace","");
            for (int page=0; page<pageBudget && count<100; page++) {
                JsonNode data;
                try {
                    var raw = SourceHttp.json(base + "/api/v1/douyin/search/fetch_video_search_v1", token, request, "抖音搜索");
                    data = raw.path("data");
                    if (raw.path("code").asInt(200)!=200 || data.path("status_code").asInt(0)!=0 || !data.path("data").isArray())
                        throw new VideoSources.Unavailable("抖音未返回有效的视频列表。");
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw e;
                } catch (Exception e) {
                    failed = true;
                    String detail = e.getMessage() == null ? "" : e.getMessage();
                    if (detail.length() > 300) detail = detail.substring(0, 300);
                    result.withArray("warnings").add("抖音检索「"+query+"」第 "+(page+1)+" 页失败："
                        + (detail.isBlank() ? "来源未返回有效数据。" : detail));
                    break;
                }
                succeeded = true;
                result.put("searchSucceeded",true);
                for (var hit:data.path("data")) {
                    var item = hit.path("aweme_info");
                    String id = item.path("aweme_id").asText();
                    if (!id.matches("[0-9]{1,32}")) continue;
                    var row = normalize(item);
                    if (!DouyinDiscovery.inWindow(row,task)) continue;
                    queryIds.add(id);
                    if (!seen.add(id)) continue;
                    attachAnchor(item,productId,row,false);
                    row.put("searchQuery",query).put("searchUrl",searchPage(query));
                    result.withArray("leads").add(row);
                    if (++count >= 100) break;
                }
                if (data.path("has_more").asInt()==0 || data.path("cursor").asLong()<=request.path("cursor").asLong()) break;
                request.put("cursor",data.path("cursor").asLong())
                    .put("search_id",data.path("search_id").asText(data.at("/extra/logid").asText()))
                    .put("backtrace",data.path("backtrace").asText());
            }
            receipt(result, query, query, today, succeeded, failed, queryIds);
        }
        if (count == 0 && result.path("searchSucceeded").asBoolean())
            result.withArray("warnings").add("抖音商品检索没有返回本任务日期范围内的作品。");
    }

    static String searchPage(String query) {
        return "https://www.douyin.com/search/" + SourceHttp.encode(query).replace("+", "%20") + "?type=video";
    }

    private static void receipt(ObjectNode result, String planned, String actual, LocalDate day,
                                boolean succeeded, boolean partial, java.util.Set<String> ids) {
        var entry = result.withArray("searches").addObject().put("query", planned).put("searchQuery", actual)
            .put("searchUrl", searchPage(actual)).put("observedOn", day.toString()).put("provider", "抖音");
        if (!succeeded) {
            entry.put("status", "failed").putNull("candidates");
            return;
        }
        entry.put("status", partial ? "partial" : "completed").put("candidates", ids.size());
        var urls = entry.putArray("candidateUrls");
        ids.stream().sorted().limit(200).forEach(id -> urls.add("https://www.douyin.com/video/" + id));
    }

    private void searchBenchmarks(ObjectNode task, ObjectNode result) throws Exception {
        var publicationWindow = BenchmarkWindow.from(task);
        result.set("benchmarkPublicationWindow", publicationWindow.json());
        String primary = task.path("query").asText();
        var queries = new LinkedHashSet<String>();
        queries.add(primary);
        task.path("searchQueries").forEach(q -> { if (queries.size() < 20 && !q.asText().isBlank()) queries.add(q.asText()); });
        // Also search the product identity for sale-linked works while retaining cross-brand queries.
        String scopedKeyword = "";
        String name = WebDiscovery.searchName(task.path("productName").asText());
        boolean linkedOnly = task.path("requireProductLinks").asBoolean();
        boolean edited = task.path("benchmarkQueriesEdited").asBoolean();
        if (!edited && !name.isBlank() && (linkedOnly || queries.size() < 20)) {
            try {
                String compact = MediaBridge.run("productterms", JSON.createObjectNode().put("title",name),8)
                    .path("keyword").asText().strip();
                if (!compact.isBlank() && (queries.add(compact) || linkedOnly)) scopedKeyword = compact;
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw e;
            } catch (Exception e) {
                result.withArray("warnings").add("本轮未取得商品名补充检索词，已继续按主卖点和品类检索。");
            }
        }
        var captionHints = new LinkedHashSet<String>();
        if (linkedOnly && !edited) {
            var focused = new LinkedHashSet<String>();
            for (JsonNode value : task.path("cartSearchTerms")) {
                String term = value.asText("").strip();
                if (value.isTextual() && term.length() >= 2 && term.length() <= 64 && captionHints.size() < 6)
                    captionHints.add(term);
            }
            focused.addAll(captionHints);
            if (!scopedKeyword.isBlank()) focused.add(scopedKeyword);
            if (!name.isBlank()) focused.add(name);
            int queryLimit = captionHints.isEmpty() ? 5 : 10;
            queries.forEach(value -> { if (focused.size() < queryLimit) focused.add(value); });
            queries.clear();
            queries.addAll(focused);
        }
        var excluded = new HashSet<String>();
        task.path("excludedVideoIds").forEach(id -> excluded.add(id.asText()));
        String sort = excluded.isEmpty() ? "1" : "2";
        int slots = Math.clamp(task.path("requestedSlots").asInt(task.path("candidateCount").asInt(10)), 1, 100);
        var found = new LinkedHashMap<String,ObjectNode>();
        var today = LocalDate.now(ZoneId.of("Asia/Shanghai"));
        String productId = ProductCards.requestedId(task);
        int successfulPages = 0;
        for (String query : queries) {
            int before = successfulPages;
            boolean failed = false;
            var queryIds = new HashSet<String>();
            // The initial product anchors relevance. The creator's comparable video may promote another brand.
            String keyword=query.strip();
            boolean productSearch = query.equals(scopedKeyword) || linkedOnly && query.equals(name);
            boolean captionSearch=captionHints.contains(query);
            String plannedQuery=productSearch || captionSearch ? primary : query;
            boolean detailed=linkedOnly;
            // TikHub's 180-day option covers the requested window. The returned work date sets the exact cutoff.
            var request = JSON.createObjectNode().put("keyword",keyword).put("cursor",0).put("sort_type",(productSearch || captionSearch) && linkedOnly ? "0" : sort)
                .put("publish_time","180").put("filter_duration","0").put("content_type","1").put("search_id","").put("backtrace","");
            // Visit every planned query; use a deeper shared page budget so a
            // short first page does not exhaust the candidate pool.
            int pagesPerQuery = Math.max(1, Math.min(5, 30 / Math.max(1, queries.size())));
            for (int page = 0; page < pagesPerQuery; page++) {
                JsonNode data;
                JsonNode works;
                try {
                    var fetched = DouyinBenchmarkPage.fetch(base,token,request,detailed);
                    detailed = fetched.detailed();
                    data = fetched.cursorData();
                    works = fetched.works();
                    successfulPages++;
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw e;
                } catch (Exception e) {
                    failed = true;
                    result.withArray("warnings").add("「" + query + "」本页检索失败，已保留其他页取得的候选。");
                    break;
                }
                for (var item : works) {
                    String id = item.path("aweme_id").asText();
                    if (!id.matches("\\d+") || excluded.contains("dy_" + id)) continue;
                    var row = benchmarkRow(item, plannedQuery, productId);
                    row.put("searchQuery",keyword).put("searchUrl",searchPage(keyword)).put("searchProvider","抖音");
                    String day = row.path("publishedAt").asText();
                    if ((!day.isBlank() && !publicationWindow.contains(day))
                            || row.path("followerCount").asLong() > 50000 || row.path("feedAd").asBoolean()
                            || row.path("liveClip").asBoolean() || (row.has("commerce") && !row.path("commerce").asBoolean())) continue;
                    var previous = found.get(id);
                    if (previous == null || previous.path("productCards").isEmpty() && !row.path("productCards").isEmpty()
                            || previous.path("productCards").isEmpty() == row.path("productCards").isEmpty()
                                && previous.path("likes").asLong(-1) < row.path("likes").asLong(-1)) found.put(id, row);
                    if (!day.isBlank()) queryIds.add(id);
                }
                if ((!linkedOnly && queryIds.size() >= slots) || data.path("has_more").asInt() == 0 || data.path("cursor").asLong() <= request.path("cursor").asLong()) break;
                request.put("cursor",data.path("cursor").asLong()).put("search_id", data.path("search_id").asText(data.at("/extra/logid").asText()))
                    .put("backtrace",data.path("backtrace").asText());
            }
            receipt(result, plannedQuery, keyword, today, successfulPages > before, failed, queryIds);
        }
        if (successfulPages == 0) throw new VideoSources.Unavailable("本轮抖音检索均未成功，请检查来源授权或稍后重试。");
        // SimilarVideos applies the task quota after checking the wording and the product links.
        found.values().stream().sorted(Comparator.comparingLong((ObjectNode row) -> row.path("likes").asLong(-1)).reversed())
            .limit(200).forEach(row -> result.withArray("rows").add(row));
        result.put("sourceUrl", searchPage(primary)).put("query",primary);
        if (result.withArray("rows").size() < slots) result.withArray("warnings").add("本轮合格或待核验候选不足，可调整搜索词或补充授权来源。");
    }

    static ObjectNode benchmarkRow(JsonNode item, String query, String productId) {
        var row = normalize(item);
        row.put("query",query).put("searchUrl",searchPage(query));
        var followers = item.at("/author/follower_count");
        if (followers.isIntegralNumber() && followers.asLong() >= 0) row.put("followerCount",followers.asLong());
        attachAnchor(item, productId, row, false);
        if (!row.path("productCards").isEmpty()) row.put("commerce",true).put("productEvidenceUrl",row.path("url").asText());
        // Positive ad flags exclude known sponsored items. Missing metadata is left for human review.
        if (item.path("is_ads").asBoolean(false)) row.put("feedAd",true);
        if (item.path("is_live_clip").isBoolean()) row.put("liveClip",item.path("is_live_clip").booleanValue());
        if (row.has("likes")) row.put("interactionEvidenceUrl",row.path("url").asText());
        return row;
    }

    static boolean matchesProduct(JsonNode item, String id) {
        return ProductCards.read(item,id).findValues("matched").stream().anyMatch(JsonNode::asBoolean);
    }

    static void attachAnchor(JsonNode item, String product, ObjectNode row, boolean fromDetail) {
        var cards = ProductCards.read(item, product);
        if (!cards.isEmpty() || !row.has("productCards")) row.set("productCards",cards);
        row.put("cardChecked",fromDetail || !cards.isEmpty());
        var video = item.path("video");
        if (!video.at("/play_addr/url_list/0").asText().isBlank())
            row.set("_media",JSON.createObjectNode().put("mediaUrl",video.at("/play_addr/url_list/0").asText())
                .put("width",row.path("videoWidth").asInt()).put("height",row.path("videoHeight").asInt())
                .put("duration",row.path("durationMs").asDouble()/1000));
    }

    static ObjectNode normalize(JsonNode item) {
        String id = item.path("aweme_id").asText(), desc = item.path("desc").asText();
        String url = "https://www.douyin.com/video/" + id;
        String title=desc.isBlank() ? "抖音视频 "+id : desc.lines().findFirst().orElse(desc);
        var row = JSON.createObjectNode().put("id", id).put("url", url).put("sourceUrl", url)
            .put("platform","抖音").put("title",title.substring(0,Math.min(4096,title.length())))
            .put("description",desc);
        var likes = item.at("/statistics/digg_count");
        if (likes.isIntegralNumber() && likes.asLong() >= 0) row.put("likes", likes.asLong());
        long timestamp = item.path("create_time").asLong();
        if (timestamp > 0) row.put("publishedAt",Instant.ofEpochSecond(timestamp).atZone(ZoneId.of("Asia/Shanghai")).toLocalDate().toString());
        var video = item.path("video");
        var play = video.path("play_addr");
        var dimensions = video.path("width").asInt()>0 && video.path("height").asInt()>0 ? video : play;
        int w=dimensions.path("width").asInt(), h=dimensions.path("height").asInt();
        if (w>0 && h>0 && w<=32768 && h<=32768) row.put("videoWidth",w).put("videoHeight",h);
        long ms=video.path("duration").asLong();
        if (ms<=0) ms=item.path("duration").asLong();
        if (ms>0 && ms<=86_400_000) row.put("durationMs",ms);
        StringBuilder labels = new StringBuilder(desc);
        for (var entity : item.path("text_extra")) {
            String hashtag = entity.path("hashtag_name").asText();
            if (hashtag.equals("真人口播") || hashtag.equals("电子音") || hashtag.equals("AI配音")) labels.append(" #").append(hashtag);
        }
        // Photo slideshows can carry a synthetic video length for playback; it does not make them a short video.
        if (item.path("images").isArray() && !item.path("images").isEmpty()) {
            row.put("isPhotoPost",true);
        } else {
            String format = format(row.path("videoWidth").asInt(),row.path("videoHeight").asInt(),
                                   row.path("durationMs").asDouble()/1000,labels.toString());
            if (!format.isEmpty()) row.put("format",format)
                .put("formatEvidence",format.equals("竖屏极短视频")?"尺寸和时长":"作品发布者的明确形式标签");
        }
        return row;
    }

    static String format(int width, int height, double seconds, String labels) {
        if (width > 0 && height > width && seconds > 0 && seconds <= 15) return "竖屏极短视频";
        var tags = FORMAT_TAG.matcher(labels);
        boolean live=false, tts=false;
        while (tags.find()) {
            if (tags.group(1).equals("真人口播")) live=true;
            else tts=true;
        }
        if (live && !tts) return "真人口播";
        if (tts && !live) {
            if (width > height && height > 0) return "横屏电子音";
            if (height > width && width > 0) return "竖屏电子音";
        }
        return "";
    }
}
