"""Apply the exact upstream v0.6.0-beta HTTP transport boundary.

The upstream MIT source is fetched by immutable commit in Docker. Abort
on any changed anchor; an update requires re-review, not a fuzzy patch.
We keep upstream parsing/muxing and the platform TLS implementation.
"""
from pathlib import Path
import sys


def patch(root: Path, file: str, changes: list[tuple[str, str]]) -> None:
    path = root / file
    source = path.read_text(encoding="utf-8-sig")
    for old, new in changes:
        if source.count(old) != 1:
            raise SystemExit(f"Upstream anchor changed in {file}: {old[:80]}")
        source = source.replace(old, new)
    path.write_text(source, encoding="utf-8")


def main(root: Path) -> None:
    patch(root, "src/N_m3u8DL-RE.Common/Util/HTTPUtil.cs", [
        ("        ServerCertificateCustomValidationCallback = (sender, cert, chain, sslPolicyErrors) => true,\n",
         "        UseCookies = false,\n"),
        ("    private static async Task<HttpResponseMessage> DoGetAsync(string url, Dictionary<string, string>? headers = null)\n    {",
         """    private static readonly Uri? CookieOrigin = CreateCookieOrigin();
    private static readonly CookieContainer ScopedCookies = LoadScopedCookies();

    private static Uri? CreateCookieOrigin()
    {
        var path = Environment.GetEnvironmentVariable("DOWNLOADER_MANIFEST_COOKIE_FILE");
        var origin = Environment.GetEnvironmentVariable("DOWNLOADER_MANIFEST_COOKIE_ORIGIN");
        if (string.IsNullOrEmpty(path) && string.IsNullOrEmpty(origin)) return null;
        if (string.IsNullOrEmpty(origin))
            throw new InvalidOperationException("Invalid cookie configuration");
        var uri = RequireHttpUrl(origin);
        if (uri.AbsolutePath != "/" || !string.IsNullOrEmpty(uri.Query) || !string.IsNullOrEmpty(uri.Fragment))
            throw new InvalidOperationException("Invalid cookie configuration");
        return uri;
    }

    private static CookieContainer LoadScopedCookies()
    {
        var jar = new CookieContainer();
        var file = Environment.GetEnvironmentVariable("DOWNLOADER_MANIFEST_COOKIE_FILE");
        if (CookieOrigin == null || string.IsNullOrEmpty(file)) return jar;
        try
        {
            if (new FileInfo(file).Length > 1000000) throw new InvalidOperationException();
            var lines = File.ReadAllLines(file);
            if (lines.Length == 0 || (lines[0] != "# Netscape HTTP Cookie File" && lines[0] != "# HTTP Cookie File"))
                throw new InvalidOperationException();
            foreach (var raw in lines.Skip(1))
            {
                var line = raw.StartsWith("#HttpOnly_") ? raw.Substring(10) : raw;
                if (line.Length == 0 || line.StartsWith("#")) continue;
                var f = line.Split('\\t');
                if (f.Length != 7 || (f[1] != "TRUE" && f[1] != "FALSE") ||
                    (f[3] != "TRUE" && f[3] != "FALSE") || !f[2].StartsWith("/") ||
                    !long.TryParse(f[4], out var expiry) || expiry < 0 ||
                    f.Any(part => part.Any(ch => ch < 32 || ch == 127)))
                    throw new InvalidOperationException();
                var domain = f[0].TrimStart('.').ToLowerInvariant();
                var host = CookieOrigin.IdnHost.ToLowerInvariant();
                if (host != domain && !(f[1] == "TRUE" && host.EndsWith("." + domain, StringComparison.Ordinal))) continue;
                var cookie = new Cookie(f[5], f[6], f[2]) { Secure = f[3] == "TRUE" };
                if (expiry != 0)
                {
                    var end = DateTimeOffset.FromUnixTimeSeconds(expiry);
                    if (end <= DateTimeOffset.UtcNow) continue;
                    cookie.Expires = end.UtcDateTime;
                }
                // Add as host-only even if the export grants wider domain scope.
                jar.Add(CookieOrigin, cookie);
            }
        }
        catch (Exception) { throw new InvalidOperationException("Invalid cookie export"); }
        return jar;
    }

    private static bool IsCookieOrigin(Uri? target) =>
        CookieOrigin != null && target != null && target.Scheme == CookieOrigin.Scheme &&
        target.IdnHost == CookieOrigin.IdnHost && target.Port == CookieOrigin.Port;

    public static void AttachScopedCookies(HttpRequestMessage request)
    {
        var target = request.RequestUri;
        if (!IsCookieOrigin(target)) return;
        var header = ScopedCookies.GetCookieHeader(target!);
        if (!string.IsNullOrEmpty(header)) request.Headers.TryAddWithoutValidation("Cookie", header);
    }

    public static bool IsCookieOriginOrUnconfigured(HttpRequestMessage request)
    {
        var target = request.RequestUri;
        return IsCookieOrigin(target) &&
            (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("DOWNLOADER_MANIFEST_COOKIE_FILE")) ||
             !string.IsNullOrEmpty(ScopedCookies.GetCookieHeader(target!)));
    }

    private static async Task<HttpResponseMessage> DoGetAsync(string url, Dictionary<string, string>? headers = null)
    {"""),
        ("    private static async Task<HttpResponseMessage> DoGetAsync(string url, Dictionary<string, string>? headers = null)\n    {",
         """    public static Uri RequireHttpUrl(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps)
            || !string.IsNullOrEmpty(uri.UserInfo))
            throw new InvalidOperationException("Only remote HTTP(S) resources are allowed");
        return uri;
    }

    private static async Task<HttpResponseMessage> DoGetAsync(string url, Dictionary<string, string>? headers = null, int redirectDepth = 0)
    {
        RequireHttpUrl(url);
        if (redirectDepth >= 8)
            throw new InvalidOperationException("Manifest redirect limit reached");"""),
        ("                    return await DoGetAsync(redirectedUrl, headers);",
         "                    webResponse.Dispose();\n                    return await DoGetAsync(redirectedUrl, headers, redirectDepth + 1);"),
        ("        Logger.Debug(webRequest.Headers.ToString());", "        AttachScopedCookies(webRequest);"),
        ("        var webResponse = await AppHttpClient.SendAsync(webRequest, HttpCompletionOption.ResponseHeadersRead);",
         "        var webResponse = await AppHttpClient.SendAsync(webRequest, HttpCompletionOption.ResponseHeadersRead);\n        if (webResponse.StatusCode == HttpStatusCode.Unauthorized && IsCookieOriginOrUnconfigured(webRequest)) Console.Error.WriteLine(\"__DOWNLOADER_MANIFEST_AUTH_401__\");"),
        ("""        if (url.StartsWith("file:"))
        {
            return await File.ReadAllBytesAsync(new Uri(url).LocalPath);
        }""", "        RequireHttpUrl(url);"),
        ('        using HttpRequestMessage request = new(HttpMethod.Post, Url);',
         '        using HttpRequestMessage request = new(HttpMethod.Post, RequireHttpUrl(Url));\n        AttachScopedCookies(request);'),
    ])
    patch(root, "src/N_m3u8DL-RE/Util/DownloadUtil.cs", [
        ("long? fromPosition = null, long? toPosition = null)\n    {\n        Logger.Debug(ResString.fetch + url);",
         "long? fromPosition = null, long? toPosition = null, int redirectDepth = 0)\n    {\n        if (redirectDepth >= 8) throw new InvalidOperationException(\"Segment redirect limit reached\");\n        Logger.Debug(ResString.fetch + url);"),
        ("""        if (url.StartsWith("file:"))
        {
            var file = new Uri(url).LocalPath;
            return await CopyFileAsync(file, path, speedContainer, fromPosition, toPosition);
        }""",
         """        if (url.StartsWith("file:", StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Local segment files are not allowed");"""),
        ("new HttpRequestMessage(HttpMethod.Get, new Uri(url))",
         "new HttpRequestMessage(HttpMethod.Get, HTTPUtil.RequireHttpUrl(url))"),
        ("        Logger.Debug(request.Headers.ToString());", "        HTTPUtil.AttachScopedCookies(request);"),
        ("            using var response = await AppHttpClient.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationTokenSource.Token);",
         "            using var response = await AppHttpClient.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationTokenSource.Token);\n            if (response.StatusCode == System.Net.HttpStatusCode.Unauthorized && HTTPUtil.IsCookieOriginOrUnconfigured(request)) Console.Error.WriteLine(\"__DOWNLOADER_MANIFEST_AUTH_401__\");"),
        ("return await DownloadToFileAsync(redirectedUrl, path, speedContainer, cancellationTokenSource, headers, fromPosition, toPosition);",
         "return await DownloadToFileAsync(redirectedUrl, path, speedContainer, cancellationTokenSource, headers, fromPosition, toPosition, redirectDepth + 1);"),
    ])
    patch(root, "src/N_m3u8DL-RE.Parser/StreamExtractor.cs", [
        ("""        if (url.StartsWith("file:"))
        {
            var uri = new Uri(url);
            this.rawText = await File.ReadAllTextAsync(uri.LocalPath);
            parserConfig.OriginalUrl = parserConfig.Url = url;
        }
        else if (url.StartsWith("http"))
        {
            parserConfig.OriginalUrl = url;
            (this.rawText, url) = await HTTPUtil.GetWebSourceAndNewUrlAsync(url, parserConfig.Headers);
            parserConfig.Url = url;
        }
        else if (File.Exists(url))
        {
            url = Path.GetFullPath(url);
            this.rawText = await File.ReadAllTextAsync(url);
            parserConfig.OriginalUrl = parserConfig.Url = new Uri(url).AbsoluteUri;
        }""",
         """        HTTPUtil.RequireHttpUrl(url);
        parserConfig.OriginalUrl = url;
        (this.rawText, url) = await HTTPUtil.GetWebSourceAndNewUrlAsync(url, parserConfig.Headers);
        parserConfig.Url = url;"""),
    ])
    patch(root, "src/N_m3u8DL-RE.Parser/Processor/HLS/DefaultHLSKeyProcessor.cs", [
        ("""            else if (File.Exists(uri))
            {
                encryptInfo.Key = File.ReadAllBytes(uri);
            }
""", ""),
    ])
    print("Pinned upstream HTTP-only/TLS patch applied", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
