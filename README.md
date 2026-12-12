# Slicer WebSub Extension

<p align="center">
  <img src="WebSubInterface/docs/images/banner.jpg" alt="Slicer WebSub Banner" width="100%">
</p>

The Slicer [WebSub](https://www.w3.org/TR/websub/) extension is a  messaging infrastructure that connects users of medical image displays, worklists, reporting tools, conferencing tools, remote inference models and AI orchestrators.

## Overview

The original aim of this project was to  promote and develop interoperability in medical imaging applications as a sandbox for the [IHE Integrated Reporting Application](https://profiles.ihe.net/RAD/IRA/) workflow. Over time, it has moved on to supporting the needs researchers and educators.  Supporting [IHE AI Results](https://wiki.ihe.net/index.php/AI_Results) is a work in progress.
 
This repository supplies the **HUB** and the Slicer Qt **Image Display** client connection. Inference workers live in the sister [SlicerWebSub-workers](https://github.com/mbellehumeur/SlicerWebSub-workers) repository. Together with [javascript clients](https://github.com/mbellehumeur/SlicerWebSub-js), the system includes:

- **HUB** actor: a WebSub hub for communication between applications and users
- **WORKLIST_CLIENT** actor: a worklist application that can query openEHR, XDS-I.b repositories and provides links to IDC segroulette series (described [here](https://github.com/mbellehumeur/SlicerWebSub-js#worklist-and-classroom))
- **IMAGE_DISPLAY** actor: medical imaging viewers
- **EVIDENCE_CREATOR** actor: medical imaging inference models (described [here](https://github.com/mbellehumeur/SlicerWebSub-workers))
- **REPORT_CREATOR** actor: an openEHR and CDA reporting example (WIP)
- **IMAGE_ARCHIVE** actor: the [Imaging Data Commons](https://imaging.datacommons.cancer.gov/) and the [3D Slicer](https://www.slicer.org/) DICOM DB as read-only image archives
- **IDENTITY_PROVIDER** actor: authentication / identity provider with integration to the hub [OIDC endpoints](WebSubInterface/hub/docs/oidc.md) or built-in hub anonymous/mock authentication


Web applications can easily connect to the hub and publish/receive events with the JS client.  In the example below, a viewer defines the events that it wants to receive and then connects to create a permanent websocket connection that will allow it to receive events, publish events and query the other applications for information:

```javascript
import HubClient from '@slicer-hub/client';

const client = new HubClient({
    hub_endpoint: 'http://127.0.0.1:2018/api/hub',
    productName: 'MY-VIEWER',
    events: ['imagingstudy-open', 'imagingstudy-close','status-request','scene-update'],
    autoReconnect: true 
  });

client.onMessage((message) => {
  const event = message?.event;
  if (event === 'imagingstudy-open' || event === 'imagingstudy-close') {
    // 1. Process open / close (load or clear the study)
  } else if (event === 'status-request') {
    // 2. Respond to status-request (e.g. SceneViews / current context, priors viewed, tool in use, ect.)
  } else if (event === 'scene-update') {
    // 3. Update the scene during conferencing
  }
});

await client.connect(); // authenticate + token + subscribe 
```

The extension also includes features for education that are independent of the IHE Integrated Reporting workflow:

- an example [classroom application](https://bellehumeur-engineering.com/classroom-client/) ([demo video](https://youtu.be/ENyYdJ_fHYI))
- an example worklist application for creating, saving, and uploading teaching files and cohorts for class preparation
- conferencing for collaborative viewing and teaching
- a [vanishing brush tool](https://youtu.be/xKQEOs1_9Bg?si=-gtvlB3aeq3KF-dX) for temporary annotations during conferencing
- export to STL for 3D printing

Research and 3D Slicer functionalities, also independent of IHE, are included:

- File transfer between applications 
- Medical Reality scenes communication for conferencing
- SceneViews status on request with the long term goal of inference for multi-application hanging protocols.
- Status-request messaging for using current information from other applications in the workflow
- Slicer Qt Image Display client and DICOM DB study list (same python/websocket client)


File transfer allows inference servers to send their results directly back to the viewers without having to archive them to PACS first.  Research file formats like NIfTI, NRRD, and Zarr can be used.   Transfer is realized with multi-part POST to the hub and then GET retrieves from the receiving applications and service providers.  The file naming policy is decribed [here](WebSubInterface/docs/module/filename-policy.md). 



## Background

Slicer WebSub is an extension of [FHIRcast](https://fhircast.hl7.org/). FHIRcast is the standard replacing Epic’s file drop interface for integration with PACS and reporting systems. It provides a secure event messaging infrastructure using a hub with websocket subscriptions.  The hub expands on the initial FHIRcast design to support research and education with additional data types and it utilizes more of the built-in capabilities of the WebSub infrastructure such as conferencing and chat.  For an overview of common features and differences with FHIRcast see [WebSubInterface/docs/module/hub-description.md](WebSubInterface/docs/module/hub-description.md).


<p align="center">
  <img src="WebSubInterface/docs/images/hub-admin.png" alt="Hub admin portal" width="100%">
</p>


You can try WebSub integration with the [Slicer WebSub worklist example](https://bellehumeur-engineering.com/worklist-client/). 

<p align="center">
  <a href="https://bellehumeur-engineering.com/worklist-client/">
    <img src="WebSubInterface/docs/images/worklist-client.png" alt="Hub worklist client" width="100%">
  </a>
</p>



## Extension Features

The extension features a hub and the Image Display client (3D Slicer Qt viewer + DICOM DB). Inference models such as Total Segmentator run as WebSub workers in the sibling [SlicerWebSub-workers](https://github.com/mbellehumeur/SlicerWebSub-workers) repo.

### Hub

The hub is a stateless routing appliance that distributes messages and handles data transfer requests over WebSocket to each client.

<p align="center">
  <img src="WebSubInterface/docs/images/hub-ui.png" alt="Hub UI" width="80%">
</p>

Browser clients are not shipped in the extension. Use **Download SPA clients…** in this panel to fetch `spa-clients.zip` from the [`spa-clients`](https://github.com/mbellehumeur/SlicerWebSub/releases/tag/spa-clients) release into the local hub folder (see the [hub README](WebSubInterface/hub/README.md#spa-clients-local-hub)).

- **Worklist** — Conference worklist and viewer launcher.
- **Reporting** — WIP DICOM SR client.
- **Classroom** — Teaching / classroom client for shared sessions.
- **SlicerLive** — SlicerLive with websub client.
- **Slicer mirror** — Relay of the LiveScene stream through the hub.
- **Slim** — Slim slide viewer with websub client.
- **OHIF** — OHIF with websub client.

Restart the hub after install to serve them.

### Image Display Client

The image display client provides a PACS client type interface to the 3D Slicer viewer. Supported events include imagingstudy-open, imagingstudy-close, dicom-send, and status-request (embedded sceneview).

<p align="center">
  <img src="WebSubInterface/docs/images/ImageDisplayClient.png" alt="Image display client" width="80%">
</p>

It also forwards LiveScene events to the hub and provides access to DICOMDB to the worklist client.
Here is an example of its use:

<p align="center">
  <a href="https://youtu.be/rvaVWOaYgqU">
    <img src="https://img.youtube.com/vi/rvaVWOaYgqU/hqdefault.jpg" alt="Image Display Client demo" width="80%">
  </a>
</p>

For inference / evidence-creator workers see [SlicerWebSub-workers](https://github.com/mbellehumeur/SlicerWebSub-workers).

<p align="center">
  <img src="WebSubInterface/docs/images/worker_control.png" alt="Worker control" width="80%">
</p>

## Installation

### Install from the 3D Slicer Extension Manager

1. Open **3D Slicer**
2. Open the **Extension Manager**
3. Search for **Slicer WebSub**
4. Click **Install**
5. Restart 3D Slicer

## Developers

| Path | Purpose |
|------|---------|
| [`WebSubInterface/`](WebSubInterface/) | Slicer module package (`WebSubInterface.py`, `Lib/`, `Resources/`, bundled runtime) |
| `WebSubInterface/hub/` | FastAPI Slicer hub (`hub.py`) |
| `SlicerWebSub-workers/` (sibling) | Inference / evidence-creator workers |
| `WebSubInterface/image_display/` | Slicer image display runtime + CLI |
| `WebSubInterface/python_client/` | Python `hub_client` package |
| [`WebSubInterface/docs/`](WebSubInterface/docs/) | Extension docs (module docs under `WebSubInterface/docs/module/`) |

CMake install copies `WebSubInterface/` into `qt-scripted-modules/WebSubInterface/` (module scripts + bundled folders).

### Quick start (no Slicer WebSub module)

```bash
cd WebSubInterface

# One-time: shared Python client
pip install -e python_client

# Terminal 1 — Hub
cd hub && pip install -r requirements.txt && python hub.py --port 2018

# Terminal 2 — WebSub worker (examples; sibling repo)
python ../SlicerWebSub-workers/neuro_seg/neuro_seg.py --local
# python ../SlicerWebSub-workers/total_segmentator/total_segmentator.py --local

# Terminal 3 — Slicer image display (Slicer required; module NOT required)
Slicer --python-script image_display/run_image_display.py -- --local --topic USER-1
```

Admin UI: http://127.0.0.1:2018/api/hub/admin

See [WebSubInterface/docs/standalone-components.md](WebSubInterface/docs/standalone-components.md) for details.

The Python `hub_client` package remains under [`WebSubInterface/python_client/`](WebSubInterface/python_client/); install and usage examples are documented in the [SlicerWebSub-workers README](https://github.com/mbellehumeur/SlicerWebSub-workers#python-client-usage).

### 3D Slicer extension (dev)

Build from this repo (`CMakeLists.txt` at repo root, module in `WebSubInterface/`). For dev, add the **repo root** to Additional module paths — Slicer discovers `WebSubInterface/WebSubInterface.py`.

Override module root at runtime with `HUB_REPO_ROOT` when needed.

Demo hub presets ship a public OAuth `client_secret` placeholder (mock hub OAuth does not validate it). Do not commit real identity-provider secrets. Install torch / nnU-Net / TotalSegmentator in the **separate Python** that runs service providers—not into 3D Slicer’s Python via the Hub module.

## License

Slicer WebSub is distributed under the [MIT License](LICENSE.txt).

## Acknowledgements

**3D Slicer** — open-source platform for medical image computing from the [3D Slicer community](https://www.slicer.org/). This extension is built for and distributed through the 3D Slicer extension ecosystem.

**Imaging Data Commons** — cloud-based repository of publicly available cancer imaging data from the [National Cancer Institute](https://imaging.datacommons.cancer.gov/). Slicer WebSub uses IDC as a read-only image archive and for worklist / Slim demos.

**TotalSegmentator** was created by the Department of Research and Analysis at University Hospital Basel. If you use it, please cite the Radiology: Artificial Intelligence paper ([DOI](https://doi.org/10.1148/ryai.230024), [free preprint](https://arxiv.org/abs/2208.05868)). If you use it for MR images, please cite the TotalSegmentator MRI *Radiology* paper ([DOI](https://doi.org/10.1148/radiol.241613), [free preprint](https://arxiv.org/abs/2405.19492)).

**nnU-Net** — TotalSegmentator is heavily based on nnU-Net. Please cite: Isensee, F., Jaeger, P.F., Kohl, S.A.A. et al. "nnU-Net: a self-configuring method for deep learning-based biomedical image segmentation." Nat Methods (2020). https://doi.org/10.1038/s41592-020-01008-z

**IDC Claude** — builds custom worklists from natural-language queries against the [Imaging Data Commons](https://portal.imaging.datacommons.cancer.gov/) (National Cancer Institute) using Anthropic Claude. Query guidance follows the [IDC skill](https://github.com/ImagingDataCommons/imaging-data-commons-skill).

**SegRoulette** — worklist demo that randomly samples public DICOM SEG series paired with source images from the [Imaging Data Commons](https://imaging.datacommons.cancer.gov/) (National Cancer Institute). Cite the IDC *RadioGraphics* paper when using this data in research (see Citations).

**idc-index** — official [Imaging Data Commons](https://github.com/ImagingDataCommons/idc-index) Python package for local DuckDB SQL against IDC metadata and DICOM series download URLs; used by the IDC Claude service provider. See Citations below for the IDC / idc-index paper.

**OHIF** — open-source zero-footprint viewer from the [Open Health Imaging Foundation](https://ohif.org/).

**Slim** — interoperable slide microscopy viewer from the [Imaging Data Commons](https://github.com/ImagingDataCommons/slim) (National Cancer Institute).

**SlicerLive** — experimental WebGPU live 3D Slicer scenes in the browser from [SlicerLive](https://github.com/pieper/SlicerLive/); used for IRA / slicer-mirror demos served from the hub.

## Citations

Cite these when using Slicer WebSub with the corresponding platform or worker.

### Platform

- **3D Slicer** — Fedorov A, Beichel R, Kalpathy-Cramer J, et al. 3D Slicer as an Image Computing Platform for the Quantitative Imaging Network. Magn Reson Imaging. 2012;30(9):1323–1341. https://doi.org/10.1016/j.mri.2012.05.001
- **Imaging Data Commons (IDC)** — Fedorov A, Longabaugh WJR, Pot D, et al. National Cancer Institute Imaging Data Commons: Toward Transparency, Reproducibility, and Scalability in Imaging Artificial Intelligence. RadioGraphics. 2023;43(12):e230180. https://doi.org/10.1148/rg.230180 (also covers idc-index research use)
- **SlicerLive** — Pieper S. SlicerLive. https://github.com/pieper/SlicerLive (no journal paper yet; used for IRA / slicer-mirror demos)

### Inference / evidence creators

- **nnU-Net** — Isensee, F., Jaeger, P.F., Kohl, S.A.A. et al. "nnU-Net: a self-configuring method for deep learning-based biomedical image segmentation." Nat Methods (2020). https://doi.org/10.1038/s41592-020-01008-z (TotalSegmentator, DentalSegmentator, EUCAIM, and nnU-Net-based MHub models)
- **TotalSegmentator (CT)** — Wasserthal J, Breit HC, Meyer MT, et al. TotalSegmentator: Robust Segmentation of 104 Anatomic Structures in CT Images. Radiol Artif Intell. 2023;5(5):e230024. https://doi.org/10.1148/ryai.230024
- **TotalSegmentator (MRI)** — Akinci D'Antonoli T, Berger LK, Indrakanti AK, et al. TotalSegmentator MRI: Robust Sequence-independent Segmentation of Multiple Anatomic Structures in MRI. Radiology. 2025;314(2):e241613. https://doi.org/10.1148/radiol.241613
- **DentalSegmentator** — Dot G, et al. DentalSegmentator: robust open source deep learning-based CT and CBCT image segmentation. Journal of Dentistry. 2024;147:105130. https://doi.org/10.1016/j.jdent.2024.105130 (also cite nnU-Net)
- **TorchXRayVision** — Cohen JP, Viviano JD, Bertin P, et al. TorchXRayVision: A library of chest X-ray datasets and models. Proceedings of The 5th International Conference on Medical Imaging with Deep Learning (MIDL), PMLR 172:231–249, 2022. https://proceedings.mlr.press/v172/cohen22a.html
- **FleXray** — Butoi VI, Gopalakrishnan V, Guttag JV, Dalca AV, Dey N. FleXray: Universal Clinical X-ray Segmentation. arXiv:2609.26756. https://arxiv.org/abs/2609.26756
- **Vox2SegLAM** — Rekik et al. Automatic Landmark-Based Segmentation of Human Subcortical Structures in MRI. arXiv:2605.14221. https://arxiv.org/abs/2605.14221

Individual [MHub.ai](https://mhub.ai) model citations are listed on each model page and in FHIR Device resources under `SlicerWebSub-workers/omi/fhir/Device/`.

## Standards and trademarks

DICOM® is the registered trademark of the National Electrical Manufacturers Association (NEMA) for its standards publications relating to digital imaging and communications in medicine. FHIR® and related HL7 marks are registered trademarks of Health Level Seven International (HL7). IHE® is a registered trademark of HIMSS. OHIF® is a trademark of the Open Health Imaging Foundation. Imaging Data Commons® is a trademark of the National Cancer Institute. OsiriX® is a registered trademark of Pixmeo SARL.

The Slicer WebSub (including its hub, clients, and documentation) references ideas, workflows, and vocabulary drawn from these standards—such as DICOM objects and metadata, FHIR and FHIRcast-style context and events, and IHE actor roles (for example, Image Display and Evidence Creator)—and product names such as OHIF, and Imaging Data Commons solely to describe interoperability behavior.

Slicer WebSub is not part of these standards. It is not published by NEMA, HL7, or HIMSS, and is not an IHE Integration Profile, a FHIR implementation guide, or a DICOM conformance statement. Use of standard names and terms does not imply endorsement, certification, or official status. All other product and company names are trademarks of their respective owners.
