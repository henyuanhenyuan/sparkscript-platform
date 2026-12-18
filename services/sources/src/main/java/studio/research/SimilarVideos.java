package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.HashSet;
import static studio.research.SourceServer.JSON;

final class SimilarVideos {
    static String platform(String url) {
        String host=URI.create(url).getHost().toLowerCase(java.util.Locale.ROOT);
        if (host.equals("youtu.be")) return "youtube.com";
        for (String domain:List.of("youtube.com","bilibili.com","douyin.com","kuaishou.com","xiaohongshu.com"))
            if (host.equals(domain) || host.endsWith("."+domain)) return domain;
        return host;
    }

    static List<ObjectNode> diverse(Collection<ObjectNode> rows) {
        var groups=new LinkedHashMap<String,ArrayDeque<ObjectNode>>();
        for (var row:rows)
            groups.computeIfAbsent(platform(row.path("url").asText()),key->new ArrayDeque<>()).add(row);
        var mixed=new ArrayList<ObjectNode>();
        while (!groups.isEmpty()) {
            var buckets=groups.values().iterator();
            while (buckets.hasNext()) {
                var bucket=buckets.next();
                mixed.add(bucket.removeFirst());
                if (bucket.isEmpty()) buckets.remove();
            }
        }
        return mixed;
    }

    static void select(ObjectNode task,ObjectNode report) throws Exception {
        var input=JSON.createObjectNode().put("productName",task.path("productName").asText())
            .put("searchName",WebDiscovery.searchName(task.path("productName").asText()))
            .put("category",task.path("category").asText()).put("query",task.path("query").asText());
        var hits=input.putArray("hits");
        input.set("excludedVideoIds",task.path("excludedVideoIds"));
        var window = BenchmarkWindow.from(task);
        var records=new LinkedHashMap<String,ObjectNode>();
        for (var item:report.path("rows")) {
            var row=(ObjectNode)item;
            String url=row.path("url").asText();
            if (!WebDiscovery.video(url) || url.equals(task.path("productUrl").asText()) || url.equals(task.path("resolvedUrl").asText())) continue;
            if (excluded(row,window)) continue;
            if (row.path("publishedAt").asText().isBlank()) {
                report.withArray("leads").add(row);
                continue;
            }
            if (platform(url).equals("xiaohongshu.com") && !row.path("mediaVerified").asBoolean()) {
                report.withArray("leads").add(row); continue;
            }
            if (records.putIfAbsent(url,row)!=null) continue;
            var candidate=hits.addObject().put("url",url);
            var titles=candidate.putArray("productTitles");
            row.path("productCards").forEach(card -> {
                String title=card.path("title").asText();
                if (!title.isBlank()) titles.add(title);
            });
            for (String key:List.of("title","description","searchSnippet")) {
                String value=row.path(key).asText();
                candidate.put(key,value.substring(0,Math.min(value.length(),16000)));
            }
        }
        var accepted=report.putArray("rows");
        int slots=Math.clamp(task.path("requestedSlots").asInt(task.path("candidateCount").asInt(10)),1,200);
        if (!hits.isEmpty()) {
            var matches=new ArrayList<ObjectNode>();
            try {
                var ranked=MediaBridge.run("benchrank",input,15);
                ranked.path("ignored").forEach(url -> records.remove(url.asText()));
                var identities=new HashSet<String>();
                for (var result:ranked.path("ranked")) {
                    var row=records.remove(result.path("url").asText());
                    if(row!=null && identities.add(result.path("id").asText())) {
                        matches.add(row.put("similarityEvidence",result.path("evidence").asText()));
                    }
                }
            } catch (Exception ex) {
                if (ex instanceof InterruptedException) throw ex;
                report.withArray("warnings").add("内容匹配服务未完成，已取得的作品链接保留为待核验线索。");
            }
            var withProductLinks = new ArrayList<ObjectNode>();
            var stillToVerify = new ArrayList<ObjectNode>();
            for (var match : matches) {
                boolean linked = match.path("productCards").findValues("url").stream()
                    .anyMatch(value -> value.isTextual() && !value.asText().isBlank());
                (linked ? withProductLinks : stillToVerify).add(match);
            }
            var ordered = new ArrayList<>(diverse(withProductLinks));
            if (task.path("requireProductLinks").asBoolean()) {
                stillToVerify.stream().limit(100).forEach(report.withArray("leads")::add);
            } else {
                ordered.addAll(diverse(stillToVerify));
            }
            ordered.stream().limit(slots).forEach(accepted::add);
            records.values().stream().limit(100).forEach(report.withArray("leads")::add);
        }
        if (accepted.size()<slots)
            report.withArray("warnings").add("本轮找到 "+accepted.size()+" 条有内容匹配依据的对标，待补名额为 "+(slots-accepted.size())+" 条。");
    }

    static boolean excluded(ObjectNode row,BenchmarkWindow window) {
        if (row.path("commerce").isBoolean() && !row.path("commerce").asBoolean()
            || row.path("liveClip").asBoolean() || row.path("feedAd").asBoolean()
            || row.path("followerCount").asLong()>50_000) return true;
        var published=row.path("publishedAt").asText();
        return !published.isBlank() && !window.contains(published);
    }
}
