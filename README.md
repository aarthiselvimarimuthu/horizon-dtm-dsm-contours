<div align="center">

# Horizon Terrain Studio

**Turn LiDAR point clouds, elevation rasters and survey points into DSM, DTM and contour lines, right in your browser.**

Contours in meters, inches and feet · Export to GeoTIFF, Shapefile, DXF, KML, GeoPackage and more · Runs offline with no installation

[**Live demo**](https://your-username.github.io/horizon-terrain-studio/) · [Features](#features) · [Quick start](#quick-start) · [Formats](#supported-formats) · [How it works](#how-it-works)

![License](https://img.shields.io/badge/license-MIT-orange)
![No install](https://img.shields.io/badge/install-none-2ea44f)
![Works offline](https://img.shields.io/badge/works-offline-38c6bd)
![Made with JavaScript](https://img.shields.io/badge/made%20with-JavaScript-f7df1e)

![Horizon Terrain Studio: DTM with contours, profile and inspector](docs/screenshots/profile.png)

</div>

---

## Why Horizon?

Making contours from LiDAR usually means installing desktop GIS software, chaining command-line tools,
or uploading data to a cloud service. Horizon does the whole job in one web page:

- **Nothing to install:** open `index.html` and start working.
- **Your data stays private:** files are processed locally in your browser and never uploaded.
- **Works offline:** every library is bundled in `lib/`.
- **Imperial and metric:** contours in meters, **inches** and feet at the same time, each with its own interval.
- **Ready for GIS and CAD:** outputs open directly in QGIS, ArcGIS, Global Mapper, AutoCAD / Civil 3D and Google Earth.

## Features

| | |
|---|---|
| **Ground classification** | Progressive morphological filter (Zhang et al.), existing class 2, or "all points are ground" for survey data |
| **Noise removal** | Removes isolated spikes and pits, and skips ASPRS noise classes 7 and 18 |
| **DSM** | Highest return or mean elevation per cell |
| **DTM** | TIN (Delaunay triangulation) or smooth Laplace-pyramid interpolation, with gap filling up to a set distance |
| **nDSM** | Object heights (buildings, trees) = DSM − DTM |
| **Contours** | Marching squares with joined polylines, Gaussian pre-smoothing, Douglas–Peucker simplification, Chaikin rounding, minimum length filter and index contours |
| **Map viewer** | Pan and zoom, shaded relief, colour ramps, contour labels, layer opacity, scale bar, live coordinates with lat/lon |
| **Inspector** | Click anywhere to read DSM, DTM and object height in m, ft and in |
| **Elevation profile** | Draw a line to see a DSM/DTM cross-section with hover readout |
| **3D terrain** | Orbit, pan and zoom over the DSM or DTM with adjustable vertical exaggeration and draped contours |
| **Reports** | Statistics, histogram, console log and a JSON processing report |
| **Synthetic sample** | A generated LiDAR tile with hills, a stream, buildings and trees, for trying the tool without data |

<table>
<tr>
<td><img src="docs/screenshots/map.png" alt="2D map with contours"></td>
<td><img src="docs/screenshots/3d.png" alt="3D terrain view"></td>
</tr>
<tr>
<td align="center">Shaded DTM with meter contours</td>
<td align="center">3D DSM with draped contours</td>
</tr>
</table>

## Quick start

### Option 1: open the file

1. Download or clone this repository.
2. Double-click **`index.html`**. It runs in Chrome, Edge or Firefox.
3. Click **Load sample LiDAR tile**, then **Run pipeline**.

### Option 2: local web server

```bash
git clone https://github.com/your-username/horizon-terrain-studio.git
cd horizon-terrain-studio
python -m http.server 8000
# open http://localhost:8000
```

### Option 3: GitHub Pages

Go to **Settings → Pages → Deploy from a branch → `main` / root**. Your copy will be live at
`https://your-username.github.io/horizon-terrain-studio/`.

## Workflow

```
 ┌────────────┐   ┌──────────────┐   ┌────────────┐   ┌────────────┐
 │ 1. Input   │ → │ 2. Surfaces  │ → │ 3. Contours│ → │ 4. Export  │
 │ LAS/LAZ,   │   │ noise filter │   │ m / in / ft│   │ rasters,   │
 │ GeoTIFF,   │   │ ground (PMF) │   │ smoothing, │   │ vectors,   │
 │ CSV …      │   │ DSM · DTM    │   │ index lines│   │ LAS, report│
 └────────────┘   └──────────────┘   └────────────┘   └────────────┘
```

1. **Input data:** drop a file. The CRS (EPSG) and vertical units are read from the file when it
   includes them; otherwise, set them yourself.
2. **Surface models:** choose the grid resolution (picked automatically from point density) and the
   ground filter settings.
3. **Contours:** turn on any mix of meter, inch and feet sets, each with its own interval and
   "index every N" setting.
4. **Export:** tick the layers and formats you want, then download one ZIP bundle.

## Supported formats

### Input

| Type | Formats |
|---|---|
| Point clouds | **LAS** 1.0–1.4 (point formats 0–10), **LAZ** (compressed), **PLY** (ASCII and binary), **PTS**, **XYZ**, **CSV**, **TXT** |
| Elevation rasters | **GeoTIFF / COG**, **Esri ASCII grid** (`.asc`), **SRTM HGT** |
| Survey points | **CSV / TXT** with X, Y, Z columns (header names detected automatically), **GeoJSON** points |

### Output

| Product | Formats |
|---|---|
| DSM, DTM, nDSM | GeoTIFF (Float32, georeferenced), ASCII grid + `.prj`, XYZ, PNG + world file |
| Hillshade | GeoTIFF (8-bit), PNG + world file |
| Contours | **Shapefile** (PolyLineZ), **DXF** R12 (CAD layers + labels), **GeoJSON**, **GeoPackage**, **KML**, **KMZ**, **CSV** (WKT), **GML 3.2**, **SVG** |
| Point cloud | Classified **LAS 1.2** (ground, vegetation, building, noise) |
| Documentation | JSON processing report, README inside the bundle |

**Contour attributes**

| Field | Description |
|---|---|
| `ELEV_M` | Elevation in meters |
| `ELEV_IN` | Elevation in inches |
| `ELEV_FT` | Elevation in feet |
| `VALUE` | Elevation in the contour set's own unit |
| `UNIT` | `m`, `in` or `ft` |
| `CTYPE` | `index` or `inter` (intermediate) |
| `LABEL` | Ready-made label, e.g. `8352 in` |
| `LEN_M` | Line length in meters |

**DXF layers:** `CONT_M_INDEX`, `CONT_M_INTER`, `CONT_M_LABEL` (and the same for `IN` and `FT`).
Each polyline has its true elevation, so it can be used directly as a surface breakline in Civil 3D.

## How it works

| Step | Method |
|---|---|
| Binning | Points are gridded into min, max, mean and count per cell |
| Noise | A cell is removed when it stands more than *T* meters above or below all of its 8 neighbours |
| Ground | **Progressive morphological filter**: repeated openings with growing windows (1 → max window) and slope-based height thresholds |
| DTM | Ground points → **Delaunay TIN** → raster, with remaining gaps filled by multi-resolution Laplace inpainting |
| Masking | Morphological closing keeps the result inside the data footprint |
| Hillshade | Horn's method, azimuth 315°, altitude 45° |
| Contours | **Marching squares** with saddle handling → segment joining → Douglas–Peucker → Chaikin |

## Project structure

```
horizon-terrain-studio/
├── index.html               # the whole application (HTML + CSS + JavaScript)
├── lib/                     # bundled third-party libraries (offline)
│   ├── geotiff.js           # GeoTIFF reading
│   ├── proj4.js             # coordinate transforms
│   ├── laz-perf.js          # LAZ decompression (WebAssembly)
│   ├── lazperf-wasm.js      # LAZ decoder binary
│   ├── delaunator.min.js    # Delaunay triangulation
│   ├── three.min.js         # 3D view
│   ├── jszip.min.js         # ZIP / KMZ packaging
│   ├── sql-asm.js           # GeoPackage (SQLite)
│   └── licenses/
├── docs/screenshots/
├── THIRD_PARTY_NOTICES.txt
├── LICENSE
└── README.md
```

## Coordinate systems

Built-in definitions: WGS 84 (4326), Web Mercator (3857), all **WGS 84 UTM** zones (326xx / 327xx),
NAD83 UTM, ETRS89 UTM, GDA2020 MGA, **WGS 84 / India NSF LCC (7755)**, British National Grid,
Lambert-93 and CH1903+ LV95. For any other CRS, paste its **proj4** definition in step 1 (definitions
are available on [epsg.io](https://epsg.io)).

## Limits

Because everything runs inside the browser:

- Grids are capped at about **2.6 million cells**. The resolution is raised automatically when needed.
- Point clouds over **14 million points** are thinned on load.
- **E57, ERDAS IMG and NetCDF** are not supported yet.
- KML, KMZ and WGS 84 exports need a known EPSG code or a proj4 definition.

For very large projects, use a desktop pipeline such as PDAL and GDAL.

## Roadmap

- [ ] Web Worker processing for larger datasets
- [ ] Batch processing of multiple tiles with a mosaic
- [ ] Boundary polygon clipping
- [ ] Volume calculation (cut/fill) between two surfaces
- [ ] Slope and aspect rasters
- [ ] E57 input

## Contributing

Pull requests are welcome. For major changes, please open an issue first to discuss what you would
like to change.

1. Fork the repository.
2. Create a branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m "Add my feature"`
4. Push the branch: `git push origin feature/my-feature`
5. Open a pull request.

## License

Released under the **MIT License**; see [LICENSE](LICENSE).
Bundled libraries keep their own licences; see [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).

## Acknowledgements

Built with [geotiff.js](https://github.com/geotiffjs/geotiff.js),
[proj4js](https://github.com/proj4js/proj4js), [laz-perf](https://github.com/hobuinc/laz-perf),
[Delaunator](https://github.com/mapbox/delaunator), [three.js](https://github.com/mrdoob/three.js),
[JSZip](https://github.com/Stuk/jszip) and [sql.js](https://github.com/sql-js/sql.js).

Ground filter based on: Zhang, K. et al. (2003), *A progressive morphological filter for removing
nonground measurements from airborne LIDAR data*, IEEE Transactions on Geoscience and Remote Sensing, 41(4).
