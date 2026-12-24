# SAULI Ollama worker for RunPod

This is a small SAULI implementation. It does not contain code from the
unlicensed `runpod-workers/worker-ollama` repository. The image uses the
official `ollama/ollama:0.32.15` base and `runpod==2.5.0` Python SDK.

The worker accepts the existing FastAPI adapter's `input.model`, `messages`,
`format`, `options`, `think`, and `stream` fields. It requires
`qwen3.5:9b-q8_0`, a JSON schema, `think=false`, and `stream=false`. It accepts
either no images for text-only tasks or exactly two base64 images for analysis.
It forwards both images, the schema and options to Ollama's `/api/chat`, with
`think=false` at the top level. It returns a one-element array containing the
native Ollama response, as the existing FastAPI RunPod adapter expects.

`start.sh` requires the endpoint's existing writable network volume at
`/runpod-volume`. It uses `/runpod-volume/ollama/models`, pulls the configured
model only when absent, and preloads it before accepting jobs. Model weights,
photos, and credentials are not baked into the image.

## Licenses and dependency audit

The [Ollama source](https://github.com/ollama/ollama/blob/main/LICENSE) and
[RunPod SDK](https://pypi.org/project/runpod/2.5.0/) declare MIT licenses.
The runtime SDK dependency tree was checked locally: all 101 installed Python
packages had license metadata. Most use MIT, Apache, BSD, ISC, PSF, or Unlicense.
The tree also contains `certifi` and `pathspec` under MPL 2.0, `paramiko`
under LGPL 2.1, and `tqdm` under MIT and MPL 2.0. These are separate installed
libraries; no code from them is copied into SAULI's worker sources.

Each Docker build runs `verify_licenses.py` against the **actual image** and
stores `/app/PYTHON-LICENSES.txt` inside it. The GitHub test job uploads a
license report as a workflow artifact. The build fails if a package has no
recognized license metadata or an MPL/LGPL package lacks its license text.
Those package license files remain in the image's Python environment. Review
the report when updating the SDK or base
image. The existing [qwen3.5:9b-q8_0 model license](https://ollama.com/library/qwen3.5%3A9b-q8_0/blobs/7339fa418c9a)
is Apache 2.0; its weights stay on the attached volume and are not published
in the worker image.

## Offline tests and build

```bash
python3 -m pip install pytest
python3 -m pytest deploy/runpod-worker/test_worker.py -q
docker build -t sauli-ollama-worker:sauli-v1 deploy/runpod-worker
```

Tests mock the Ollama HTTP API. They require no GPU, RunPod endpoint, or paid
inference. A local Docker build is optional; the GitHub workflow builds on a
GitHub runner after it is added to the repository.

## GitHub Container Registry

The existing `.github/workflows/runpod-ollama-worker.yml` workflow runs tests
on pull requests that change this worker. Its manual **workflow_dispatch** run
builds the image on GitHub. In **Actions > RunPod Ollama worker > Run workflow**,
leave **Publish the tested image to GHCR** off for a build-only check. Only
select it after publication approval. The workflow uses `GITHUB_TOKEN` and
publishes an immutable tag:

```text
ghcr.io/<lowercase-owner>/<lowercase-repo>-ollama-worker:sauli-v1-<full-commit-sha>
```

The workflow summary records the image digest. Prefer the digest reference
`ghcr.io/<owner>/<repo>-ollama-worker@sha256:<digest>` in RunPod. Keep the GHCR
package private. In RunPod **Credentials > Container Registry Auth**, add a
GHCR credential (`ghcr.io`, GitHub username, classic token with
`read:packages`) and select it for the endpoint image. Do not put this token
in the image or worker environment.

## Update the existing endpoint after approval

1. Record the current endpoint image and endpoint ID, the attached volume ID,
   model environment, GPU, and worker settings for rollback. Keep the existing
   queue-based endpoint and its ID; the FastAPI adapter already uses it.
2. Open **RunPod Serverless > existing endpoint > Edit Endpoint**. Replace only
   the container image with the published digest. Select the GHCR registry
   credential if the package is private. If a shared template is bound to the
   endpoint, check its other users before changing the image.
3. Keep the RTX 4090, one GPU, the same 30 GB network volume, and
   `OLLAMA_MODEL=qwen3.5:9b-q8_0`. Do not set `HF_MODEL` or
   `HF_QUANTIZATION`. Verify the volume remains attached under
   **Advanced > Network Volumes** and will mount at `/runpod-volume`.
4. Save the endpoint. Check the image digest and startup logs for `Using cached
   model qwen3.5:9b-q8_0` and `Model preloaded: qwen3.5:9b-q8_0`. Do not submit
   a paid inference request until separately approved.

For rollback, restore the recorded image on the same endpoint. The volume and
model data are not changed by the image update.
