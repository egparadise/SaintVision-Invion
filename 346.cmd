jq -ce '{default: .workspace.profile, destinations: ((.workspace | if has("destinations") then .destinations else [] end) | map(.profile))}' profile.json \
  | python3 -B tools/node_workspace_profile_digest.py --expect "$(tr -d '\r\n' < baseline)"
