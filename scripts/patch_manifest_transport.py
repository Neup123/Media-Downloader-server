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
        ("""        if (url.StartsWith("file:"))
        {
            return await File.ReadAllBytesAsync(new Uri(url).LocalPath);
        }""", "        RequireHttpUrl(url);"),
        ('        using HttpRequestMessage request = new(HttpMethod.Post, Url);',
         '        using HttpRequestMessage request = new(HttpMethod.Post, RequireHttpUrl(Url));'),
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
