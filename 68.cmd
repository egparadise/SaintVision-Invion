jq -ce '{default: .workspace.profile, destinations: ((.workspace | if has("destinations") then .destinations else [] end) | map(.profile))}' "$API_JSON" \
  | python3 -B tools/node_workspace_profile_digest.py
