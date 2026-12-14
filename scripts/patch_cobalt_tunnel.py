"""Pin cobalt's internal tunnel and constrain private cookie processes.

Apply to the verified upstream source before building. Fail closed if its exact
source shape changes. Keep this patch alongside the corresponding source.
"""
import sys
from pathlib import Path


def patch(root: Path) -> None:
    path = root / "api/src/core/itunnel.js"
    source = path.read_text(encoding="utf-8")
    old = "        port: 0,\n        host: '127.0.0.1',"
    new = "        port: 9001,\n        host: '127.0.0.1',"
    if source.count(old) != 1:
        raise ValueError("Unexpected cobalt tunnel listener source")
    path.write_text(source.replace(old, new), encoding="utf-8")

    def replace_exact(relative, old, new):
        target = root / relative
        original = target.read_text(encoding="utf-8")
        if original.count(old) != 1:
            raise ValueError("Unexpected cobalt private-cookie source: " + relative)
        target.write_text(original.replace(old, new), encoding="utf-8")

    # Wait for the native cookie loader before the authenticated API is
    # available. An unreadable or malformed file must abort the child boot.
    replace_exact("api/src/core/api.js", """    http.createServer(app).listen({""",
        """    if (env.cookiePath) {
        await Cookies.setup(env.cookiePath);
    }

    http.createServer(app).listen({""")
    replace_exact("api/src/core/api.js", """        if (env.cookiePath) {
            Cookies.setup(env.cookiePath);
        }

""", "")
    replace_exact("api/src/processing/cookie/manager.js",
        """        console.error('error:', e);
    }
}""", """        throw new Error('Configured cookie load failed');
    }
}""")
    # Keep only the original, scope-checked header for this one job. Native
    # response-cookie updates otherwise lose the incoming path/domain scope.
    replace_exact("api/src/processing/cookie/manager.js",
        """    if (!cookie) return;

    const parsed""", """    if (!cookie || process.env.COOKIE_PATH) return;

    const parsed""")
    # The upstream flat header is permitted only on its reviewed provider
    # hosts. No automatic redirects in a credential-bearing provider flow.
    replace_exact("api/src/processing/services/instagram.js",
        """    const dispatcher = obj.dispatcher;""",
        """    const dispatcher = obj.dispatcher;
    const fetch = (input, init) => {
        if (!process.env.COOKIE_PATH) return globalThis.fetch(input, init);
        const url = new URL(input);
        if (url.protocol !== 'https:' || url.port || url.username || url.password
            || !['www.instagram.com', 'i.instagram.com', 'instagram.com'].includes(url.hostname))
            throw new Error('Private cookie origin rejected');
        return globalThis.fetch(input, { ...init, redirect: 'error' });
    };""")
    replace_exact("api/src/processing/services/youtube.js",
        """                return fetch(request, {
                    ...init,
                    dispatcher: o.dispatcher
                });""",
        """                if (process.env.COOKIE_PATH) {
                    if (url.protocol !== 'https:' || url.port || url.username || url.password
                        || !(url.hostname === 'youtube.com' || url.hostname.endsWith('.youtube.com')))
                        throw new Error('Private cookie origin rejected');
                    return fetch(request, { ...init, redirect: 'error', dispatcher: o.dispatcher });
                }
                return fetch(request, {
                    ...init,
                    dispatcher: o.dispatcher
                });""")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
