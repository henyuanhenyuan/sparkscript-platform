package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Files;
import java.util.HashMap;
import java.util.concurrent.TimeUnit;

/** Narrow subprocess boundary for the maintained Playwright and yt-dlp adapters. */
final class MediaBridge {
    static JsonNode run(String mode, ObjectNode task, int seconds) throws Exception {
        String defaultPython = System.getProperty("os.name", "").toLowerCase(java.util.Locale.ROOT).startsWith("win")
            ? "python" : "python3";
        var command = new ProcessBuilder(SourceHttp.env("MEDIA_PYTHON", defaultPython), SourceHttp.env("MEDIA_BRIDGE","bridge.py"), mode);
        return execute(command, task, seconds, mode);
    }

    static JsonNode execute(ProcessBuilder command, ObjectNode task, int seconds, String mode) throws Exception {
        boolean streaming = mode.equals("metadata") || mode.equals("websearch");
        var result = Files.createTempFile("research-source-", ".json");
        Process process = null;
        try {
            process = command.redirectOutput(result.toFile()).redirectError(ProcessBuilder.Redirect.DISCARD).start();
            try (var in = process.getOutputStream()) { SourceServer.JSON.writeValue(in, task); }
            boolean finished = process.waitFor(seconds, TimeUnit.SECONDS);
            if (!finished) {
                stop(process);
                if (!streaming || !process.waitFor(2, TimeUnit.SECONDS))
                    throw new VideoSources.Unavailable("平台采集超时，请重试或导入授权导出。");
            }
            if (Files.size(result) > 16_000_000) throw new VideoSources.Unavailable("媒体读取结果过大。");
            if (mode.equals("metadata")) return metadataResult(Files.readAllBytes(result), task, finished && process.exitValue() == 0);
            if (mode.equals("websearch")) return searchResult(Files.readAllBytes(result), finished && process.exitValue() == 0);
            if (process.exitValue() != 0) throw new VideoSources.Unavailable("媒体读取服务异常。");
            var output = SourceServer.JSON.readTree(result.toFile());
            if (output == null || !output.isObject()) throw new VideoSources.Unavailable("媒体读取服务返回格式无效。");
            if (output.has("error")) throw new VideoSources.Unavailable(output.path("error").asText());
            return output;
        } finally {
            if (process != null && process.isAlive()) stop(process);
            // Windows can retain the redirected output handle briefly after waitFor().
            for (int attempt = 0; ; attempt++) {
                try { Files.deleteIfExists(result); break; }
                catch (java.nio.file.FileSystemException locked) {
                    if (attempt == 3) { result.toFile().deleteOnExit(); break; }
                    try {
                        Thread.sleep(30L << attempt);
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        result.toFile().deleteOnExit();
                        break;
                    }
                }
            }
        }
    }

    private static void stop(Process process) {
        process.descendants().forEach(ProcessHandle::destroyForcibly);
        process.destroyForcibly();
    }

    static ObjectNode searchResult(byte[] data, boolean finished) throws Exception {
        var output = SourceServer.JSON.createObjectNode();
        var hits = output.putArray("hits");
        var warnings = output.putArray("warnings");
        var searches = output.putArray("searches");
        boolean complete = false;
        int start = 0;
        for (int i=0; i<data.length; i++) {
            if (data[i] != '\n') continue;
            var record = SourceServer.JSON.readTree(data,start,i-start);
            start = i+1;
            if (record == null) continue;
            if (record.path("hit").isObject()) hits.add(record.get("hit"));
            if (record.path("searchSucceeded").asBoolean()) output.put("searchSucceeded",true);
            if (record.path("search").isObject()) searches.add(record.get("search"));
            if (record.path("warning").isTextual()) warnings.add(record.get("warning"));
            if (record.path("error").isTextual()) warnings.add(record.get("error"));
            complete |= record.path("complete").asBoolean(false);
        }
        if (!finished || !complete) warnings.add("部分公开搜索未完成，已保留本轮取得的线索。");
        return output;
    }

    static ObjectNode metadataResult(byte[] data, ObjectNode task, boolean finished) throws Exception {
        var verified = new HashMap<String, JsonNode>();
        boolean complete = false;
        String error = "平台核验未完成，请重试或补充来源证据。";
        int start = 0;
        for (int i = 0; i < data.length; i++) {
            if (data[i] != '\n') continue;
            // A final record without its newline may have been killed during serialization.
            JsonNode record = SourceServer.JSON.readTree(data, start, i - start);
            start = i + 1;
            if (record == null) continue;
            JsonNode row = record.path("row");
            if (row.isObject() && row.path("url").isTextual()) verified.putIfAbsent(row.get("url").asText(), row);
            if (record.has("error")) error = record.get("error").asText();
            if (record.path("complete").asBoolean(false)) complete = true;
        }
        var output = SourceServer.JSON.createObjectNode();
        var rows = output.putArray("rows");
        // Retain search ordering and accept only candidate URLs from the original request.
        for (JsonNode hit : task.path("hits")) {
            JsonNode row = verified.remove(hit.path("url").asText());
            if (row != null) rows.add(row);
        }
        if (!finished || !complete) {
            if (rows.isEmpty()) throw new VideoSources.Unavailable(error);
            output.put("partial", true);
        }
        return output;
    }
}
