"""Read the private provider's metadata for this registered OAuth client."""

import json
import sys

domain = sys.argv[1]
metadata = json.load(sys.stdin)
if metadata["issuer"] != "https://" + domain:
    sys.exit("Unexpected OAuth issuer")
metadata["token_endpoint_auth_methods_supported"] = ["client_secret_basic"]
metadata["scopes_supported"] = ["openid", "profile", "email", "offline_access", "memory"]
json.dump(metadata, sys.stdout)
