package studio.research;

import com.fasterxml.jackson.databind.JsonNode;

/** Settings overrides are scoped to one authenticated API job. Keep each secret paired with its saved URL. */
record Connection(boolean enabled, String baseUrl, String token) {
    static Connection read(JsonNode settings, String id, String baseVariable, String defaultUrl, String tokenVariable) {
        if (settings != null && settings.has(id)) {
            var saved = settings.get(id);
            return new Connection(saved.path("enabled").asBoolean(false), saved.path("baseUrl").asText("").strip(),
                                  saved.path("apiKey").asText("").strip());
        }
        return new Connection(true,SourceHttp.env(baseVariable, defaultUrl),tokenVariable == null ? "" : SourceHttp.env(tokenVariable, ""));
    }
}
