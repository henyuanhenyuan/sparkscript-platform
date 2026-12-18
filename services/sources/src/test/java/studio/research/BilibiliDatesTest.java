package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.time.LocalDate;
import java.util.LinkedHashMap;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static studio.research.SourceServer.JSON;

class BilibiliDatesTest {
    final LocalDate today=LocalDate.of(2026,12,2);
    ObjectNode info(String bvid,int aid,LocalDate date) {
        var response=JSON.createObjectNode().put("code",0);
        response.putObject("data").put("aid",aid).put("bvid",bvid)
            .put("pubdate",date.atStartOfDay(BilibiliDates.SHANGHAI).toEpochSecond());
        return response;
    }

    @Test void readsBeyondTenHitsAndDoesNotPromoteOldOrUnknownVideos() throws Exception {
        var hits=new LinkedHashMap<String,ObjectNode>();
        for (int i=1;i<=14;i++) {
            String url="https://www.bilibili.com/video/av"+i+"/";
            hits.put(url,JSON.createObjectNode().put("url",url));
        }
        String other="https://www.douyin.com/video/12";
        hits.put(other,JSON.createObjectNode().put("url",other));
        var report=JSON.createObjectNode();
        BilibiliDates.verify(hits,report,14,BenchmarkWindow.ending(today),selector->{
            int id=Integer.parseInt(selector.substring(4));
            if (id==12) return JSON.createObjectNode().put("code",62002);
            if (id==13) throw new java.io.IOException("fixture");
            return info("BV1234567890",id,id<11 ? today.minusDays(90) : today.minusDays(89));
        });
        String result="https://www.bilibili.com/video/av11/";
        assertEquals(2,hits.size());  // av14 is the same public work as av11.
        assertTrue(hits.containsKey(other));
        assertEquals(today.minusDays(89).toString(),hits.get(result).path("publishedAt").asText());
        assertEquals(BilibiliDates.API+"aid=11",hits.get(result).path("publicationEvidenceUrl").asText());
        assertEquals(2,report.path("leads").size());
        assertFalse(report.at("/leads/0").has("publishedAt"));
    }

    @Test void requiresMatchingPublishedWorkAndUsesLocalDay() {
        var item=info("BV1Ex411Z7dQ",56884637,today);
        assertEquals("aid=56884637",BilibiliDates.selector("https://www.bilibili.com/video/av56884637/?p=1"));
        assertEquals("bvid=BV1Ex411Z7dQ",BilibiliDates.selector("https://www.bilibili.com/video/BV1Ex411Z7dQ/"));
        assertNull(BilibiliDates.parse("aid=41",item));
        assertNull(BilibiliDates.parse("bvid=BV1234567890",item));
        assertEquals(today,BilibiliDates.parse("aid=56884637",item).day());
        assertEquals(today,BilibiliDates.parse("bvid=BV1Ex411Z7dQ",item).day());
    }
}
