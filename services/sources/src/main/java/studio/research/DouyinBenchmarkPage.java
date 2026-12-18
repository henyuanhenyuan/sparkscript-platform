package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

/** Normalize the two documented TikHub video search formats before applying the task criteria. */
final class DouyinBenchmarkPage {
    record Page(JsonNode cursorData, JsonNode works, boolean detailed) {}

    static Page parse(JsonNode response, boolean detailed) throws VideoSources.Unavailable {
        JsonNode data = response.path("data");
        if (response.path("code").asInt(200) != 200 || data.path("status_code").asInt(0) != 0)
            throw new VideoSources.Unavailable("抖音未返回有效的对标搜索结果。");
        var works = SourceServer.JSON.createArrayNode();
        if (data.path("business_data").isArray()) {
            for (JsonNode hit : data.path("business_data")) {
                JsonNode work = hit.at("/data/aweme_info");
                if (work.isObject()) works.add(work);
            }
        } else if (data.path("data").isArray()) {
            for (JsonNode hit : data.path("data")) {
                JsonNode work = hit.path("aweme_info");
                if (work.isObject()) works.add(work);
            }
        } else throw new VideoSources.Unavailable("对标搜索没有返回作品列表。");
        return new Page(data, works, detailed);
    }

    static Page fetch(String base,String token,ObjectNode request,boolean detailed) throws Exception {
        String endpoint=base+"/api/v1/douyin/search/fetch_video_search_";
        if (detailed) {
            try {
                return parse(SourceHttp.json(endpoint+"v2",token,request,"抖音详细视频检索"),true);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw interrupted;
            } catch (Exception unavailable) {
                if (request.path("cursor").asLong()!=0) throw unavailable;
            }
        }
        return parse(SourceHttp.json(endpoint+"v1",token,request,"抖音对标搜索"),false);
    }
}
