python tools/link_business_node.py --tenant fixture --node fixture
# 출력 JSON에서 reason=="ready", os_type==reportedOS, node_id·certificate_sha256·channel_version·recovery_epoch 일치 확인 후 confirmation 64자리 해시 사용
python tools/link_business_node.py --tenant fixture --node fixture --confirm fixture
python tools/link_business_node.py --tenant fixture
