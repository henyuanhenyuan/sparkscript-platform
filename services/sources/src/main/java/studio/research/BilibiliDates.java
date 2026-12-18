package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** Resolve public work dates before an undated search hit can consume a current benchmark slot. */
final class BilibiliDates {
    static final String API = "https://api.bilibili.com/x/web-interface/view?";
    static final ZoneId SHANGHAI = ZoneId.of("Asia/Shanghai");
    private static final Pattern PATH = Pattern.compile("/video/(BV[0-9A-Za-z]{10}|av[0-9]{1,19})/?");

    record Publication(String work, LocalDate day) {}
    interface Lookup { JsonNode read(String selector) throws Exception; }

    static void verify(Map<String,ObjectNode> candidates, ObjectNode report, int slots, BenchmarkWindow window) throws InterruptedException {
        verify(candidates,report,Math.clamp(slots * 3,12,36),window,BilibiliDates::publicInfo);
    }

    static String selector(String url) {
        var uri=URI.create(url);
        if (!"bilibili.com".equals(SimilarVideos.platform(url))) return "";
        var match=PATH.matcher(uri.getPath());
        if (!match.matches()) return "";
        String work=match.group(1);
        return work.startsWith("av") ? "aid="+work.substring(2) : "bvid="+work;
    }

    private static JsonNode publicInfo(String selector) throws Exception {
        var request=HttpRequest.newBuilder(URI.create(API+selector)).timeout(Duration.ofSeconds(4))
            .header("Accept","application/json").header("Referer","https://www.bilibili.com/")
            .header("User-Agent","Mozilla/5.0 (compatible; DarenResearch/1.0)").GET().build();
        var response=SourceHttp.CLIENT.send(request,HttpResponse.BodyHandlers.ofInputStream());
        try (var stream=response.body()) {
            if (response.statusCode()!=200) return null;
            byte[] body=stream.readNBytes(1_000_001);
            return body.length>1_000_000 ? null : SourceServer.JSON.readTree(body);
        }
    }

    static Publication parse(String selector, JsonNode json) {
        if (json==null || !json.path("code").isIntegralNumber() || json.path("code").asInt()!=0) return null;
        var work=json.path("data");
        String bvid=work.path("bvid").asText("");
        if (!bvid.matches("BV[0-9A-Za-z]{10}") ||
            !(selector.equals("bvid="+bvid) || selector.equals("aid="+work.path("aid").asText()))) return null;
        var epoch=work.path("pubdate");
        if (!epoch.isIntegralNumber() || epoch.asLong()<=0 || epoch.asLong()>253402300799L) return null;
        return new Publication(bvid,Instant.ofEpochSecond(epoch.asLong()).atZone(SHANGHAI).toLocalDate());
    }

    static void verify(Map<String,ObjectNode> candidates,ObjectNode report,int budget,BenchmarkWindow window,Lookup source) throws InterruptedException {
        var bilibili=new LinkedHashMap<String,String>();
        var requests=new LinkedHashMap<String,Callable<Publication>>();
        for (String url:candidates.keySet()) {
            if (!"bilibili.com".equals(SimilarVideos.platform(url))) continue;
            String key=selector(url);
            bilibili.put(url,key);
            if (!key.isEmpty() && requests.size()<budget)
                requests.putIfAbsent(key,()->parse(key,source.read(key)));
        }
        if (bilibili.isEmpty()) return;
        var verified=new LinkedHashMap<String,Publication>();
        var keys=new ArrayList<>(requests.keySet());
        try (var pool=Executors.newFixedThreadPool(4,Thread.ofVirtual().factory())) {
            var futures=pool.invokeAll(requests.values(),12,TimeUnit.SECONDS);
            for (int i=0;i<futures.size();i++) try {
                if (!futures.get(i).isCancelled()) verified.put(keys.get(i),futures.get(i).get());
            } catch (java.util.concurrent.ExecutionException ignored) { /* Preserve the hit as an undated lead. */ }
        }
        var works=new HashSet<String>();
        int outside=0, unknown=0;
        for (var entry:bilibili.entrySet()) {
            var row=candidates.get(entry.getKey());
            var date=verified.get(entry.getValue());
            if (date!=null) {
                row.put("publishedAt",date.day().toString()).put("publicationEvidenceUrl",API+entry.getValue());
                if (!window.contains(date.day())) outside++;
                else if (works.add(date.work())) continue;
            } else {
                unknown++;
                report.withArray("leads").add(row);
            }
            candidates.remove(entry.getKey());
        }
        if (outside+unknown>0) report.withArray("warnings").add("哔哩哔哩官方作品日期核验："+outside+
            " 条超出近 90 天范围，"+unknown+" 条发布时间待核验，保留为线索。");
    }
}
