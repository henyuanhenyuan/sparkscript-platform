package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;

final class SourceHttp {
    static final HttpClient CLIENT = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();

    static String env(String key, String fallback) {
        String value = System.getenv(key);
        return value == null || value.isBlank() ? fallback : value.strip();
    }

    static String encode(String text) { return URLEncoder.encode(text, StandardCharsets.UTF_8); }

    static JsonNode json(String url, String token, JsonNode payload, String provider) throws Exception {
        var req = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(12)).header("Accept", "application/json");
        if (!token.isEmpty()) req.header("Authorization", "Bearer " + token);
        if (payload != null) req.header("Content-Type", "application/json").POST(
            HttpRequest.BodyPublishers.ofByteArray(SourceServer.JSON.writeValueAsBytes(payload)));
        var response = CLIENT.send(req.build(), HttpResponse.BodyHandlers.ofInputStream());
        try (var in = response.body()) {
            if (response.statusCode() != 200)
                throw new VideoSources.Unavailable(provider + " 返回 HTTP " + response.statusCode() + "，请检查授权或稍后重试。");
            byte[] body = in.readNBytes(8_000_001);
            if (body.length > 8_000_000) throw new VideoSources.Unavailable(provider + " 返回数据过大。");
            return SourceServer.JSON.readTree(body);
        }
    }
}
