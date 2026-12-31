jq -ce '.renewal.profileVersions | (type == "array") and (index("training:renewable:2") != null)' profile.json
