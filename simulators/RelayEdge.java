import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.Instant;
import java.util.Arrays;
import java.util.UUID;

/** Run with JDK 17+: java simulators/RelayEdge.java 4.2 */
public class RelayEdge {
    private static class InputError extends RuntimeException {
        InputError(String message) { super(message); }
    }

    private static URI endpoint(String url) {
        URI uri = URI.create(url);
        boolean local = "127.0.0.1".equals(uri.getHost()) || "[::1]".equals(uri.getHost());
        if (uri.getHost() == null || uri.getRawUserInfo() != null || uri.getRawQuery() != null
                || uri.getRawFragment() != null || !"/api/v1/events".equals(uri.getRawPath())
                || !("https".equals(uri.getScheme()) || (local && "http".equals(uri.getScheme())))) {
            throw new InputError("Use HTTPS ending in /api/v1/events or local loopback HTTP.");
        }
        return uri;
    }

    private static String deviceKey() {
        String key = System.getenv("RELAYGRID_EDGE_API_KEY");
        if (key == null && System.console() != null) {
            char[] input = System.console().readPassword("Device key: ");
            if (input != null) {
                key = new String(input);
                Arrays.fill(input, '\0');
            }
        }
        if (key == null || !key.matches("[A-Za-z0-9_-]{43}"))
            throw new InputError("Supply the registered device key.");
        return key;
    }

    private static java.net.http.HttpHeaders post(HttpClient client, URI uri, String key,
            String body, int expected) throws IOException, InterruptedException {
        var request = HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(10))
                .header("Content-Type", "application/json").header("X-API-Key", key)
                .POST(HttpRequest.BodyPublishers.ofString(body)).build();
        var result = client.send(request, HttpResponse.BodyHandlers.discarding());
        if (result.statusCode() != expected)
            throw new InputError("Unexpected HTTP " + result.statusCode());
        return result.headers();
    }

    private static void run(String[] args) throws IOException, InterruptedException {
        if (args.length != 1)
            throw new InputError("Pass --check or a temperature in Celsius.");
        boolean checkOnly = "--check".equals(args[0]);
        double temp = checkOnly ? 0 : Double.parseDouble(args[0]);
        if (!Double.isFinite(temp) || temp < -100 || temp > 200)
            throw new InputError("Temperature must be between -100 and 200.");
        String device = System.getenv("RELAYGRID_DEVICE_ID");
        if (device == null || !device.matches("[A-Za-z0-9_-]{2,64}"))
            throw new InputError("Set RELAYGRID_DEVICE_ID to a registered device ID.");
        URI events = endpoint(System.getenv().getOrDefault("RELAYGRID_API_URL",
                "http://127.0.0.1:8000/api/v1/events"));
        String key = deviceKey();
        var client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(4))
                .followRedirects(HttpClient.Redirect.NEVER).build();
        var headers = post(client, events.resolve("edge/check"), key,
                "{\"device_id\":\"" + device + "\"}", 200);
        long last = headers.firstValueAsLong("RelayGrid-Last-Sequence").orElse(-1);
        if (last < 0 || last == Long.MAX_VALUE)
            throw new InputError("Missing or invalid sequence. Check the server version.");
        if (checkOnly) {
            System.out.println("Connected. Last processed sequence " + last);
            return;
        }
        String id = "evt-" + UUID.randomUUID();
        String body = """
                {"schema_version":"1.0","device_id":"%s","event_id":"%s","event_type":"telemetry",
                 "timestamp":"%s","sequence_number":%s,"payload":{"temperature_c":%s}}
                """.formatted(device, id, Instant.now(), last + 1, temp);
        post(client, events, key, body, 202);
        System.out.println("Queued " + id + " as reading " + (last + 1));
    }

    public static void main(String[] args) {
        try {
            run(args);
        } catch (InputError e) {
            System.err.println(e.getMessage());
            System.exit(1);
        } catch (NumberFormatException e) {
            System.err.println("Invalid temperature or server sequence.");
            System.exit(1);
        } catch (IllegalArgumentException e) {
            // Never print invalid arguments, URLs or credential values.
            System.err.println("Check the device ID, device key, HTTPS endpoint and temperature (-100 to 200).");
            System.exit(1);
        } catch (IOException | InterruptedException e) {
            System.err.println("Request failed. Check the connection, server version and Events before retrying.");
            System.exit(1);
        }
    }
}
