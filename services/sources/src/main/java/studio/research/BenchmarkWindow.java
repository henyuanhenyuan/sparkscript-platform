package studio.research;

import com.fasterxml.jackson.databind.node.ObjectNode;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.format.DateTimeParseException;

record BenchmarkWindow(LocalDate start, LocalDate end) {
    private static final int DAYS = 90;
    private static final ZoneId SHANGHAI = ZoneId.of("Asia/Shanghai");

    static BenchmarkWindow ending(LocalDate end) {
        return new BenchmarkWindow(end.minusDays(DAYS - 1), end);
    }

    static BenchmarkWindow from(ObjectNode task) throws VideoSources.Unavailable {
        var requested = task.path("benchmarkPublicationWindow");
        if (requested.isMissingNode()) return ending(LocalDate.now(SHANGHAI));
        try {
            var window = ending(LocalDate.parse(requested.path("end").asText()));
            if (window.start().equals(LocalDate.parse(requested.path("start").asText()))) return window;
        } catch (DateTimeParseException ignored) { /* Report the invalid range to the caller. */ }
        throw new VideoSources.Unavailable("对标请求需要含首尾的最近 90 个作品发布日期。");
    }

    boolean contains(LocalDate day) {
        return !day.isBefore(start) && !day.isAfter(end);
    }

    boolean contains(String publishedAt) {
        try {
            return contains(LocalDate.parse(publishedAt.substring(0, Math.min(publishedAt.length(), 10))));
        } catch (DateTimeParseException invalid) {
            return false;
        }
    }

    ObjectNode json() {
        return SourceServer.JSON.createObjectNode().put("start", start.toString()).put("end", end.toString());
    }
}
