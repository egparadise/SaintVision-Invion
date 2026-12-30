package main

// Detached synthetic Python cryptography Ed25519 signature over node_signed_layout.DOMAIN + raw.
// The disposable private key is not retained.
const pythonLayout = "{\"configSource\":\"/synthetic/config\",\"containerSpec\":\"2222222222222222222222222222222222222222222222222222222222222222\",\"cpuArgs\":{\"executable\":\"/probe\",\"image\":\"sha256:3333333333333333333333333333333333333333333333333333333333333333\",\"profile\":\"lan-test-v1\"},\"epoch\":\"00000000-0000-4000-8000-000000000002\",\"expires\":\"2099-01-01T00:00:00Z\",\"generation\":3,\"image\":\"sha256:1111111111111111111111111111111111111111111111111111111111111111\",\"node\":\"nod_00000000000000000000000000\",\"purpose\":\"saintvision/node-nonroot-bind-layout/v1\",\"socket\":null,\"stateSource\":\"/synthetic/config/state\",\"tenant\":\"00000000-0000-4000-8000-000000000001\"}"
const pythonPub = "302a300506032b65700321003b6a5e6239eda067ae290bacf659f700aaacb3bc8191053d141c354ac57a7fcc"
const pythonSig = "c054040eeb4deedc7d5f4b517eee07740c71b12445e54648ab163730e52327c3320a3f71709226a18f55b05318941d0e61310ecb4e4821f833b9ea8394d0d00b"
