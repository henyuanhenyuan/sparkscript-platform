package studio.research;

import org.junit.jupiter.api.Test;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import static org.junit.jupiter.api.Assertions.assertEquals;

class BuyinCapabilityTest {
    @Test void onlyAuthenticatedInternalGetCanInspectTheBrowserCapability() throws Exception {
        var server=SourceServer.create(new InetSocketAddress("127.0.0.1",0),"fixture-token");
        server.start();
        try {
            var endpoint=URI.create("http://127.0.0.1:"+server.getAddress().getPort()+"/capabilities/buyin");
            var client=HttpClient.newHttpClient();
            var request=HttpRequest.newBuilder(endpoint);
            var body=HttpResponse.BodyHandlers.discarding();
            assertEquals(403,client.send(request.GET().build(),body).statusCode());
            request.header("Authorization","Bearer fixture-token").header("Origin","http://other.test");
            assertEquals(403,client.send(request.GET().build(),body).statusCode());
            assertEquals(405,client.send(request.POST(HttpRequest.BodyPublishers.noBody()).build(),body).statusCode());
            var invalid=HttpRequest.newBuilder(URI.create(endpoint+"?productId=12&productId=13"))
                .header("Authorization","Bearer fixture-token").GET().build();
            assertEquals(400,client.send(invalid,body).statusCode());
        } finally { server.stop(0); }
    }
}
