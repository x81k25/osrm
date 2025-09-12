# OSRM Preprocessing Pipeline

complete Python/Docker pipeline for downloading and preprocessing OpenStreetMap data for OSRM (Open Source Routing Machine). Primarily supports local storage with automated Docker lifecycle management.

## Project structure

```
osrm/
├── pyproject.toml                      # python project configuration
├── README.md                           # this file
├── .env                                # environment configuration
├── main.py                             # main pipeline entry point
├── .venv/                              # virtual environment (created by uv)
├── src/                                # python source code
│   ├── core/
│   │   ├── download_osm.py             # OSM data download
│   │   ├── process.py                  # docker orchestration for OSRM steps
│   │   └── transfer.py                 # S3 upload/download operations
│   └── utils/
│       └── s3_utils.py                 # S3/MinIO storage utilities 
├── tests/                              # test suite
├── data/                               # data directory structure
│   ├── raw/                            # raw OSM data downloads
│   ├── intermediate/                   # OSRM processing intermediate files
│   └── processed/                      # final server-ready OSRM files
├── docker-compose.extract.yml          # OSRM extract step
├── docker-compose.partition.yml        # OSRM partition step
├── docker-compose.customize.yml        # OSRM customize step
└── docker-compose.preprocessing.s3.yml # legacy S3 processing (deprecated)
```

## Setup

### Dependencies

Install required packages on a fresh Linux system:

**Ubuntu/Debian:**
```bash
# Update package index
sudo apt-get update

# Install Docker and Docker Compose plugin
sudo apt-get install -y docker.io docker-compose-plugin

# Install additional utilities
sudo apt-get install -y git curl

# Install uv (Python package manager)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Add current user to docker group (requires logout/login to take effect)
sudo usermod -aG docker $USER
```

**Amazon Linux 2023:**
```bash
# Update package index
sudo -E yum update -y

# Install Docker and Docker Compose plugin
sudo -E yum install -y docker

# install docker composed
sudo mkdir -p /usr/local/lib/docker/cli-plugins
sudo -E curl -SL https://github.com/docker/compose/releases/download/v2.39.3/docker-compose-linux-x86_64 -o /usr/local/lib/docker/cli-plugins/docker-compose
sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

# Install additional utilities
sudo -E yum install -y git

# Install uv (Python package manager)
sudo -E yum install python3-pip
pip install uv
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc

# Enable and start Docker service
sudo systemctl enable --now docker

# Add current user to docker group (requires logout/login to take effect)
sudo usermod -aG docker $(whoami)

# install htop for system visibility
sudo -E yum install htop
```

**Note:** After adding your user to the docker group, log out and log back in for the changes to take effect.

### Permission setup

To avoid file permission issues between host and Docker containers:

1. **Check your current groups:**
```bash
id
```

2. **Add yourself to the OSRM group (default GID 1001):**
```bash
# Add user to group 1001 (adjust GID if using different value)
sudo groupadd -g 1001 osrm 2>/dev/null || true
sudo usermod -a -G osrm $USER

# Log out and back in for group changes to take effect
```

3. **Verify group membership after re-login:**
```bash
groups
# Should show osrm or gid 1001 in the list
```

- install dependencies and configure virtual environment

```bash
uv sync
```

## environment configuration

- configure the `.env` file with your settings
- settings below shown for California

```bash
# ------------------------------------------------------------------------------
# osrm preprocessing
# ------------------------------------------------------------------------------

# OSM download configuration
OSM_DOWNLOAD_URL=http://download.geofabrik.de/north-america/us/california-latest.osm.pbf

# OSRM processing configuration
OSRM_PROFILE=car
OSRM_REGION=california

# data directory structure
OSRM_DATA_DIR=./data

# shared group ID for file permissions
# both host user and docker containers should use this GID
OSRM_GID=1001

# docker logging configuration
DOCKER_LOG_LEVEL=INFO

# ------------------------------------------------------------------------------
# osrm api-server
# ------------------------------------------------------------------------------

# server network configuration
OSRM_PORT=5000

# algorithm configuration
OSRM_ALGORITHM=mld

# ------------------------------------------------------------------------------
# s3 storage env vars -- currently not used
# ------------------------------------------------------------------------------

# S3 storage configuration (Non-Sensitive)
S3_REGION=<your-region>
S3_BUCKET=<your-bucket-name>

# S3-compatible storage credentials
S3_ENDPOINT=<your-minio-endpoint:port>
S3_ACCESS_KEY=<your-access-key>
S3_SECRET_KEY=<your-secret-key>
```

## Usage

The pipeline provides a single Python entry point with multiple operation modes:

```bash
usage: main.py [-h] [--operation {download,extract,partition,customize,complete-pipeline,download-server-data}]
               [--storage {local,s3}] [--profile {car,foot,bicycle}] [--timeout TIMEOUT] 
               [--retain-copy] [--clean-up]
```

### Quick start

**Complete pipeline:**
```bash
# default: runs complete pipeline with automatic cleanup; but leaves processed files in place
uv run python main.py

# explicit complete pipeline
uv run python main.py --operation complete-pipeline --storage local

# complete pipeline with full cleanup afterwards (removes all files and directories)
uv run python main.py --clean-up
```

**Individual operations:**

- run individual operations with automatic incremental cleanup by default

```bash
# download OSM data
uv run python main.py --operation download --storage local

# extract processing
uv run python main.py --operation extract --storage local

# partition processing
uv run python main.py --operation partition --storage local

# customize processing (final step)
uv run python main.py --operation customize --storage local
```

### Operation details

#### 1. Download operation
downloads OSM data from web:

```bash
uv run python main.py --operation download --storage local
```

#### 2. Extract operation
converts raw OSM data to OSRM intermediate files:

```bash
# process local files
uv run python main.py --operation extract --storage local
```

#### 3. Partition operation
divides routing graph into cells for efficient queries:

```bash
uv run python main.py --operation partition --storage local
```

#### 4. Customize operation
final step that prepares data for routing server:

```bash
uv run python main.py --operation customize --storage local
```

#### 5. Complete pipeline
runs all steps in sequence (download → extract → partition → customize):

```bash
# full pipeline (default operation)
uv run python main.py

# retain all intermediate files
uv run python main.py --retain-copy

# complete cleanup after pipeline
uv run python main.py --clean-up
```

#### 6. Cleanup functionality
The `--clean-up` flag completely removes all files and directories from OSRM_DATA_DIR, preserving only the `.gitkeep` file:

```bash
# cleanup-only mode (skips all operations, runs cleanup only)
uv run python main.py --clean-up

# run operation then complete cleanup (removes everything)
uv run python main.py --operation extract --clean-up
```

**Cleanup features:**
- Uses group permissions (OSRM_GID) for file removal
- Attempts permission changes (chmod 770) before deletion
- Falls back to Docker-based cleanup for stubborn files
- Preserves .gitkeep files in data directory

**Troubleshooting cleanup issues:**
```bash
# Ensure you're in the correct group
groups | grep -E "osrm|1001"

# Stop all OSRM containers before cleanup
docker compose -f docker-compose.server.yml down

# Manual Docker-based cleanup if needed
docker run --rm -v $(pwd)/data:/data alpine:latest \
  sh -c "find /data -mindepth 1 ! -name '.gitkeep' -delete"
```

### Storage modes

**Local storage (`--storage local`):**
- All files remain on local filesystem
- Fastest processing (no network transfers)
- Requires local disk space (~8GB for California)
- **Currently the only supported storage mode**

**S3 storage (`--storage s3`) - NOT WORKING:**
- ~~Efficient S3 interaction (download for extract, upload final data)~~
- ~~Suitable for production/cloud deployments~~
- ~~Requires S3/MinIO credentials in `.env`~~
- **This functionality is currently not working and should not be used**

### Additional options

```bash
# routing profiles
--profile car          # car routing (default)  
--profile foot         # walking/hiking routes
--profile bicycle      # cycling routes

# processing timeout
--timeout 3600         # seconds to wait for Docker operations (default: 3600)

# cleanup options
--retain-copy          # retain data from previous pipeline steps (default: auto-cleanup)
--clean-up             # completely delete all data files and directories after operations (preserves only .gitkeep)
```

## Testing

Run the test suite:
```bash
# run basic tests (non-S3)
uv run pytest -v --ignore=tests/test_s3_connectivity.py --ignore=tests/test_s3_utils.py
```

## Architecture

**Hybrid Python/Docker pipeline:**
- **Python**: Fast OSM downloads and Docker orchestration
- **Docker**: OSRM preprocessing using official `ghcr.io/project-osrm/osrm-backend:latest`
- **Storage**: Local storage with automatic lifecycle management
- **Processing**: Complete Multi-Level Dijkstra (MLD) pipeline

## Production deployment

the processed files are ready for OSRM routing server deployment:

```bash
# start OSRM routing server (example)
docker run -t -i -p 5000:5000 -v "${PWD}/data/processed:/data" \
  ghcr.io/project-osrm/osrm-backend:latest osrm-routed \
  --algorithm mld /data/california-latest.osrm
```

**Local deployment:**
- raw data: `data/raw/california-latest.osm.pbf`
- processed data: `data/processed/` (25 files, 4.2GB total)

- the pipeline is designed for easy portability to containerized environments.

## OSRM server deployment

- after preprocessing, the OSRM routing server can be deployed using either Docker Compose (local development) or Kubernetes (production).

### ArgoCD deployment (recommended)

- deploy OSRM using GitOps with ArgoCD for better visibility and management:

```bash
# deploy via ArgoCD ApplicationSet
kubectl apply -f osrm-appset.yaml

# check ArgoCD application status
kubectl get application osrm-server -n argocd
kubectl get applicationset osrm-appset -n argocd

# view application in ArgoCD UI for container status and health
# ArgoCD provides real-time pod status, sync state, and deployment history

# delete ArgoCD deployment
kubectl delete applicationset osrm-appset -n argocd
```

**ArgoCD features:**
- **GitOps workflow**: Automatic sync from git repository changes
- **Container visibility**: Real-time pod status and health monitoring in ArgoCD UI
- **Image updates**: Automatic image digest updates via ArgoCD Image Updater
- **Self-healing**: Automatic correction of configuration drift

### direct Kubernetes deployment (alternative)

```bash
# direct kubectl deployment (without ArgoCD)
kubectl apply -f k8s-deployment.yaml
kubectl apply -f service.yaml

# check deployment status
kubectl get pods -n experiments -l app=osrm-server
kubectl get service osrm-server-nodeport -n experiments

# view server logs
kubectl logs -l app=osrm-server -n experiments

# delete deployment
kubectl delete -f k8s-deployment.yaml -f service.yaml
```

**Access URLs:**
- **External**: `http://192.168.50.2:32050` (NodePort for client access)
- **Internal**: `osrm-server.experiments.svc.cluster.local:5000` (ClusterIP for internal services)

### Docker Compose deployment (development)

```bash
# start OSRM server with docker compose
docker compose -f docker-compose.server.yml up -d

# check server status
docker compose -f docker-compose.server.yml logs

# stop server
docker compose -f docker-compose.server.yml down
```

### Server configuration

the server uses environment variables from `.env`:

```bash
# server configuration
OSRM_PORT=5000                    # server port
OSRM_ALGORITHM=mld                # routing algorithm (Multi-Level Dijkstra)
```

### API endpoints

the OSRM server provides a comprehensive HTTP API for routing and navigation services:

#### Base URLs
```bash
# Kubernetes (external access)
http://192.168.50.2:32050

# Docker Compose (local development) 
http://localhost:5000
```

#### Available services

**1. Route service - `/route/v1/driving/{coordinates}`**

the route service calculates the fastest route between coordinates with detailed navigation information.

```bash
# Basic route between two points (SF to Oakland)
curl "http://192.168.50.2:32050/route/v1/driving/-122.4194,37.7749;-122.2711,37.8044"
# Returns: Route geometry, duration (1174.2s ≈ 19.6min), distance (18.1km)

# Route with turn-by-turn navigation steps
curl "http://192.168.50.2:32050/route/v1/driving/-122.4194,37.7749;-122.2711,37.8044?steps=true"
# Returns: Detailed turn-by-turn instructions with intersections and maneuvers

# Route with alternative paths
curl "http://192.168.50.2:32050/route/v1/driving/-122.4194,37.7749;-122.2711,37.8044?alternatives=true"
# Returns: Multiple route options with different paths

# Route without geometry overview (faster response)
curl "http://192.168.50.2:32050/route/v1/driving/-122.4194,37.7749;-122.2711,37.8044?overview=false"
# Returns: Route info without detailed geometry polyline

# Multi-waypoint route (SF → Oakland → San Jose)
curl "http://192.168.50.2:32050/route/v1/driving/-122.4194,37.7749;-122.2711,37.8044;-121.8863,37.3382"
# Returns: Route through multiple waypoints with leg-by-leg breakdown
```

**2. Nearest service - `/nearest/v1/driving/{coordinates}`**

finds the nearest road network point to given coordinates.

```bash
# Find nearest road point to SF coordinates
curl "http://192.168.50.2:32050/nearest/v1/driving/-122.4194,37.7749"
# Returns: Nearest routable point with node IDs and distance offset

# Find 3 nearest road points
curl "http://192.168.50.2:32050/nearest/v1/driving/-122.4194,37.7749?number=3"
# Returns: Array of 3 closest routable points
```

**3. Table service - `/table/v1/driving/{coordinates}` (origin-destination matrix)**

Computes distance and duration matrices between multiple points. This service generates **origin-destination matrices** that show travel times and distances from every origin to every destination - perfect for logistics, route optimization, fleet management, and delivery planning.

```bash
# Distance/duration matrix for 3 points (SF, Oakland, San Jose)
curl "http://192.168.50.2:32050/table/v1/driving/-122.4194,37.7749;-122.2711,37.8044;-121.8863,37.3382"
# Returns: Full 3x3 origin-destination matrix of distances and durations between all point pairs

# Matrix with specific source (from SF to all destinations)
curl "http://192.168.50.2:32050/table/v1/driving/-122.4194,37.7749;-122.2711,37.8044;-121.8863,37.3382?sources=0"
# Returns: 1x3 matrix from SF to all other points

# Matrix with distance and duration annotations
curl "http://192.168.50.2:32050/table/v1/driving/-122.4194,37.7749;-122.2711,37.8044?annotations=distance,duration"
# Returns: Separate distance and duration arrays for analysis
```

**4. Match service - `/match/v1/driving/{coordinates}` (GPS trace matching)**

matches GPS traces to road network - essential for cleaning noisy GPS data.

```bash
# GPS trace matching with noisy coordinates
curl "http://192.168.50.2:32050/match/v1/driving/-122.4194,37.7749;-122.4190,37.7750;-122.4185,37.7751;-122.2711,37.8044"
# Returns: Cleaned route snapped to road network with confidence scores

# Match with full overview and turn-by-turn steps
curl "http://192.168.50.2:32050/match/v1/driving/-122.4194,37.7749;-122.4190,37.7750;-122.4185,37.7751;-122.2711,37.8044?overview=full&steps=true"
# Returns: Full route geometry and detailed navigation instructions
```

**5. Trip service - `/trip/v1/driving/{coordinates}` (traveling salesman optimization)**

solves traveling salesman problem to find optimal visit order for multiple locations.

```bash
# Trip optimization for 4 cities (finds optimal order)
curl "http://192.168.50.2:32050/trip/v1/driving/-122.4194,37.7749;-122.2711,37.8044;-121.8863,37.3382;-122.2585,37.8716"
# Returns: Optimized route visiting all points with minimal total distance

# Trip with fixed start and end points
curl "http://192.168.50.2:32050/trip/v1/driving/-122.4194,37.7749;-122.2711,37.8044;-121.8863,37.3382?source=first&destination=last"
# Returns: Optimized route starting at first point, ending at last point
```

**6. Tile service - `/tile/v1/driving/tile(x,y,z).mvt` (debug vector tiles)**

generates Mapbox Vector Tiles for debugging and visualizing the routing graph.

```bash
# Vector tile for San Francisco area (zoom level 13)
curl "http://192.168.50.2:32050/tile/v1/driving/tile(1310,3166,13).mvt"
# Returns: Binary Mapbox Vector Tile (.mvt) with routing graph data

# Notes:
# - Requires zoom level 12 or higher (OSRM limitation)
# - URL format: tile(x,y,z).mvt where x,y,z follow standard web map tile coordinates
# - Returns binary protobuf data (application/x-protobuf)
# - Primarily for debugging routing graphs, not optimized for general map rendering
# - Contains two layers: 'speeds' and 'turns' with road geometries and metadata
```

#### Common parameters

- `overview`: Geometry overview (`full`, `simplified`, `false`)
- `steps`: Include turn-by-turn navigation (`true`, `false`)
- `alternatives`: Return alternative routes (`true`, `false`)
- `annotations`: Additional metadata (`duration`, `distance`, `speed`)
- `geometries`: Response geometry format (`polyline`, `polyline6`, `geojson`)

#### Response format

All endpoints return JSON responses with this structure:
```json
{
  "code": "Ok",
  "routes": [...],
  "waypoints": [...]
}
```

### Testing the server

Run the comprehensive test suite to verify all endpoints:

```bash
# Run all endpoint tests (Kubernetes)
bash tests/test_osrm_endpoints.sh

# Run all endpoint tests (Docker Compose - update script port first)
# Edit tests/test_osrm_endpoints.sh: change OSRM_PORT="32050" to OSRM_PORT="5000"
bash tests/test_osrm_endpoints.sh

# The test covers:
# Route service (basic, alternatives, steps, multi-waypoint)
# Nearest service (single/multiple points)  
# Table service (distance/duration matrix)
# Match service (GPS trace matching)
# Trip service (traveling salesman optimization)
# Tile service (vector tiles with correct URL format and zoom requirements)
# Error handling (invalid coordinates)
```

### Example coordinates (California)

- the test suite and examples use these California coordinates:
  - **San Francisco**: `-122.4194,37.7749`
  - **Oakland**: `-122.2711,37.8044`
  - **San Jose**: `-121.8863,37.3382`
  - **Berkeley**: `-122.2585,37.8716`

### API documentation

For detailed API documentation and additional parameters:
- **Official OSRM API docs**: https://project-osrm.org/docs/v5.24.0/api/
- **GitHub documentation**: https://github.com/Project-OSRM/osrm-backend/blob/master/docs/http.md