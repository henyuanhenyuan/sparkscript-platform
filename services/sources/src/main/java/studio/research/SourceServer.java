package studio.research;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;

public final class SourceServer {
    static final ObjectMapper JSON = new ObjectMapper();
    private static final Semaphore SLOTS = new Semaphore(3);

    public static void main(String[] args) throws IOException {
        var address=new InetSocketAddress(SourceHttp.env("SOURCE_BIND_HOST","127.0.0.1"),8090);
        create(address,SourceHttp.env("RESEARCH_BRIDGE_TOKEN","")).start();
    }

    static HttpServer create(InetSocketAddress address,String bridgeToken) throws IOException {
        var server = HttpServer.create(address, 32);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        var sources = new VideoSources();
        server.createContext("/healthz", exchange -> send(exchange, 200, JSON.createObjectNode().put("ok", true)));
        var capabilitySlots=new Semaphore(3);
        server.createContext("/capabilities/buyin", exchange -> {
            if (!exchange.getRequestURI().getPath().equals("/capabilities/buyin")) { error(exchange,404,"未找到该接口。"); return; }
            if (!exchange.getRequestMethod().equals("GET")) { error(exchange,405,"请使用 GET 查询状态。"); return; }
            if (exchange.getRequestHeaders().containsKey("Origin") || !authenticated(exchange,bridgeToken)) {
                error(exchange,403,"请通过工作台查询采集状态。"); return;
            }
            String query = exchange.getRequestURI().getRawQuery();
            var scope = JSON.createObjectNode();
            if (query != null) {
                if (!query.matches("productId=[0-9]{1,32}")) { error(exchange,400,"商品标识无效。"); return; }
                scope.put("productId",query.substring("productId=".length()));
            }
            if (!capabilitySlots.tryAcquire()) { error(exchange,429,"状态查询繁忙，请稍后重试。"); return; }
            try {
                var check=MediaBridge.run("buyin-status",scope,6);
                var flags=JSON.createObjectNode();
                for (String key:java.util.List.of("ready","hasSession","hasTemplate","hasBrowser","hasProductBinding","productMatches","needsProductId")) {
                    if (!check.path(key).isBoolean()) { error(exchange,503,"百应浏览器状态暂不可读。"); return; }
                    flags.put(key,check.path(key).booleanValue());
                }
                exchange.getResponseHeaders().set("Cache-Control","no-store");
                send(exchange,200,flags);
            } catch (Exception ex) { error(exchange,503,"百应浏览器状态暂不可读。"); }
            finally { capabilitySlots.release(); }
        });
        server.createContext("/collect/", exchange -> {
            if (!exchange.getRequestMethod().equals("POST")) { error(exchange, 405, "请通过 POST 采集。"); return; }
            var headers = exchange.getRequestHeaders();
            String content = headers.getFirst("Content-Type");
            if (headers.containsKey("Origin") || content == null || !content.split(";",2)[0].strip().equalsIgnoreCase("application/json")) {
                error(exchange, 403, "请通过工作台 API 发起采集。"); return;
            }
            if (!authenticated(exchange,bridgeToken)) {
                error(exchange, 401, "数据源服务凭据无效。"); return;
            }
            byte[] body = exchange.getRequestBody().readNBytes(262145);
            if (body.length > 262144) { error(exchange, 413, "采集请求过大。"); return; }
            JsonNode input;
            try {
                input = JSON.readTree(body);
            } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
                error(exchange, 400, "请求数据格式有误。"); return;
            }
            if (!(input instanceof ObjectNode task) || (task.path("productUrl").asText().isBlank()
                    && task.path("productName").asText().isBlank())) {
                error(exchange, 400, "请先录入商品名称或商品链接。"); return;
            }
            if (!SLOTS.tryAcquire()) { error(exchange, 429, "采集队列已满，请稍后重试。"); return; }
            try {
                send(exchange, 200, sources.collect(exchange.getRequestURI().getPath().substring(9), task));
            } catch (VideoSources.Unavailable e) {
                error(exchange, 422, e.getMessage());
            } catch (Exception e) {
                error(exchange, 502, "数据源请求失败，请检查连接或导入该平台的授权数据。");
            } finally { SLOTS.release(); }
        });
        return server;
    }

    private static boolean authenticated(HttpExchange exchange,String token) {
        return token.isEmpty() || MessageDigest.isEqual(("Bearer "+token).getBytes(StandardCharsets.UTF_8),
            String.valueOf(exchange.getRequestHeaders().getFirst("Authorization")).getBytes(StandardCharsets.UTF_8));
    }

    private static void error(HttpExchange exchange, int status, String message) throws IOException {
        send(exchange, status, JSON.createObjectNode().put("error", message));
    }

    private static void send(HttpExchange exchange, int status, JsonNode value) throws IOException {
        byte[] bytes = JSON.writeValueAsBytes(value);
        exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        exchange.sendResponseHeaders(status, bytes.length);
        try (var out = exchange.getResponseBody()) { out.write(bytes); }
    }
}
