#!/usr/bin/env python3

# standard library imports
import argparse
import glob
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# third-party imports
from dotenv import load_dotenv
from loguru import logger

# local imports
from src.core.download_osm import download_osm
from src.core.process import cleanup_docker
from src.core.transfer import download_from_s3, upload_to_s3

# ------------------------------------------------------------------------------
# utility functions
# ------------------------------------------------------------------------------

def complete_cleanup() -> bool:
    """
    completely delete all files and directories from OSRM_DATA_DIR while preserving only the single .gitkeep file
    
    :return: True if successful, False otherwise
    """
    data_dir = os.getenv("OSRM_DATA_DIR", "./data")
    
    if not os.path.exists(data_dir):
        logger.info(f"data directory {data_dir} does not exist, nothing to clean")
        return True
    
    total_removed_files = 0
    total_removed_dirs = 0
    failed_removals = []
    
    # first pass: remove all files except .gitkeep
    for root, dirs, files in os.walk(data_dir, topdown=False):
        for file in files:
            file_path = os.path.join(root, file)
            # preserve only the .gitkeep file in the root data directory
            if file == '.gitkeep' and root == data_dir:
                continue
            try:
                file_size = os.path.getsize(file_path)
                # try to change permissions to allow removal (works if we're in the group)
                try:
                    os.chmod(file_path, 0o770)
                except:
                    pass  # ignore permission errors
                os.remove(file_path)
                total_removed_files += 1
                logger.info(f"removed file: {file_path} ({file_size:,} bytes)")
            except PermissionError as e:
                logger.warning(f"permission denied for {file_path}: {e}")
                failed_removals.append(file_path)
            except Exception as e:
                logger.warning(f"could not remove file {file_path}: {e}")
                failed_removals.append(file_path)
        
        # remove empty directories (but not the root data directory)
        if root != data_dir:
            try:
                # try to change permissions to allow removal
                try:
                    os.chmod(root, 0o770)
                except:
                    pass
                os.rmdir(root)
                total_removed_dirs += 1
                logger.info(f"removed directory: {root}")
            except PermissionError as e:
                logger.warning(f"permission denied for directory {root}: {e}")
                failed_removals.append(root)
            except OSError as e:
                logger.warning(f"could not remove directory {root}: {e}")
                failed_removals.append(root)
    
    if failed_removals:
        logger.warning(f"failed to remove {len(failed_removals)} items")
        logger.info(f"tip: ensure you're in group {os.getenv('OSRM_GID', '1001')} and containers are stopped")
        # try Docker-based cleanup as fallback
        logger.info("attempting Docker-based cleanup for remaining files...")
        if docker_cleanup_fallback(data_dir):
            logger.success("Docker-based cleanup succeeded")
            return True
        return False
    
    logger.success(f"complete cleanup finished: {total_removed_files} files and {total_removed_dirs} directories removed from {data_dir}")
    logger.info("preserved .gitkeep file in root data directory")
    
    return True


def docker_cleanup_fallback(data_dir: str) -> bool:
    """
    use Docker container to clean up files with permission issues
    
    :param data_dir: Directory to clean
    :return: True if successful, False otherwise
    """
    import subprocess
    
    try:
        # use alpine container running as root to remove files
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{os.path.abspath(data_dir)}:/data",
            "alpine:latest",
            "sh", "-c",
            "find /data -mindepth 1 ! -name '.gitkeep' -delete 2>/dev/null || find /data -mindepth 1 ! -name '.gitkeep' -exec rm -rf {} + 2>/dev/null || true"
        ]
        
        logger.info("running Docker-based cleanup...")
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        
        if result.returncode == 0:
            logger.success("Docker-based cleanup completed")
            return True
        else:
            logger.warning(f"Docker cleanup had issues: {result.stderr}")
            return False
            
    except subprocess.TimeoutExpired:
        logger.error("Docker cleanup timed out")
        return False
    except Exception as e:
        logger.error(f"Docker cleanup failed: {e}")
        return False


def cleanup_previous_step_data(operation: str) -> bool:
    """
    remove data from previous pipeline step to save disk space.
    
    :param operation: Current operation being performed
    :return: True if successful, False otherwise
    """
    data_dir = os.getenv("OSRM_DATA_DIR", "./data")
    raw_dir = os.path.join(data_dir, "raw")
    intermediate_dir = os.path.join(data_dir, "intermediate")
    
    cleanup_map = {
        "download": [],
        "extract": [raw_dir],
        "partition": [],
        "customize": [intermediate_dir],
        "complete-pipeline": [raw_dir, intermediate_dir]
    }
    
    dirs_to_clean = cleanup_map.get(operation, [])
    
    if not dirs_to_clean:
        logger.info(f"no cleanup needed for operation: {operation}")
        return True
    
    total_removed = 0
    failed_dirs = []
    for dir_path_str in dirs_to_clean:
        dir_path = Path(dir_path_str)
        if dir_path.exists():
            try:
                file_count = sum(1 for _ in dir_path.glob("*") if _.is_file())
                # try to change permissions recursively before removal
                try:
                    for item in dir_path.rglob('*'):
                        try:
                            os.chmod(item, 0o770)
                        except:
                            pass  # ignore individual permission failures
                    os.chmod(dir_path, 0o770)
                except:
                    pass  # ignore permission change failures
                shutil.rmtree(dir_path)
                total_removed += file_count
                logger.info(f"removed directory: {dir_path} ({file_count} files)")
            except PermissionError as e:
                logger.warning(f"permission denied for directory {dir_path}: {e}")
                logger.info(f"tip: ensure you're in group {os.getenv('OSRM_GID', '1001')}")
                failed_dirs.append(dir_path_str)
            except Exception as e:
                logger.warning(f"could not remove directory {dir_path}: {e}")
                failed_dirs.append(dir_path_str)
    
    if failed_dirs:
        logger.warning(f"failed to remove {len(failed_dirs)} directories - trying Docker fallback")
        for dir_str in failed_dirs:
            if docker_cleanup_fallback(dir_str):
                logger.success(f"Docker cleanup succeeded for {dir_str}")
            else:
                return False
    
    if total_removed > 0:
        logger.success(f"cleanup completed: {total_removed} files removed from previous step(s)")
    
    return True


# ------------------------------------------------------------------------------
# pipeline operation functions
# ------------------------------------------------------------------------------

def download_only(storage_type: str = "s3") -> bool:
    """
    download OSM data only (original functionality).
    
    :param storage_type: "local" or "s3"
    :return: True if successful, False otherwise
    """
    logger.info("starting OSM data download")
    logger.info(f"storage type: {storage_type}")
    
    if not download_osm(storage_type=storage_type, s3_prefix="osrm/raw"):
        logger.error("download failed")
        return False
    
    logger.success("download completed successfully")
    return True


def download_server_data() -> bool:
    """
    download OSRM processed data from S3 for server deployment.
    
    :return: True if successful, False otherwise
    """
    logger.info("downloading OSRM server data from S3")
    
    data_dir = os.getenv("OSRM_DATA_DIR", "./data")
    processed_dir = Path(os.path.join(data_dir, "processed"))
    processed_dir.mkdir(parents=True, exist_ok=True)
    
    processed_dir_str = os.path.join(data_dir, "processed")
    if not download_from_s3("osrm/processed", processed_dir_str):
        logger.error("failed to download processed OSRM data from S3")
        return False
    
    required_extensions = [
        ".osrm.mldgr",
        ".osrm.cells",
        ".osrm.ebg",
        ".osrm.geometry"
    ]
    
    osrm_files = glob.glob(str(processed_dir / "*.osrm*"))
    
    found_extensions = set()
    for file_path in osrm_files:
        for ext in required_extensions:
            if file_path.endswith(ext):
                found_extensions.add(ext)
    
    missing_extensions = set(required_extensions) - found_extensions
    
    if missing_extensions:
        logger.error(f"missing required OSRM file extensions: {list(missing_extensions)}")
        return False
    
    result = subprocess.run(
        ["ls", "-lah", f"{processed_dir}/"],
        capture_output=True,
        text=True
    )
    logger.info("downloaded OSRM server files:")
    logger.info(result.stdout)
    
    result = subprocess.run(
        ["du", "-sh", f"{processed_dir}/"],
        capture_output=True,
        text=True
    )
    logger.info(f"total size: {result.stdout.strip()}")
    
    logger.success("OSRM server data downloaded successfully")
    logger.info("ready to start server with: docker-compose -f docker-compose.server.yml up -d")
    return True


def extract_operation(storage: str, timeout: int) -> bool:
    """
    extract OSRM data from OSM file.
    
    :param storage: Storage mode ("local" or "s3")
    :param timeout: Timeout in seconds for Docker operations
    :return: True if successful, False otherwise
    """
    from src.core.process import get_compose_file_for_step, run_docker_compose_step
    
    logger.info("OSRM extract operation")
    
    if storage == "s3":
        logger.info("S3 mode: downloading OSM data from S3 for extraction")
        osrm_region = os.getenv("OSRM_REGION", "rhode-island")
        osm_filename = f"{osrm_region}-latest.osm.pbf"
        data_dir = os.getenv("OSRM_DATA_DIR", "./data")
        raw_dir = os.path.join(data_dir, "raw")
        if not download_from_s3("osrm/raw", raw_dir, osm_filename):
            logger.error("failed to download OSM data from S3 for extraction")
            return False
    
    success = run_docker_compose_step("extract", timeout=timeout)
    cleanup_docker(get_compose_file_for_step("extract"))
    
    if success:
        logger.success("OSRM extract operation completed")
    else:
        logger.error("OSRM extract operation failed")
    
    return success


def partition_operation(storage: str, timeout: int) -> bool:
    """
    partition OSRM data for Multi-Level Dijkstra.
    
    :param storage: Storage mode ("local" or "s3")
    :param timeout: Timeout in seconds for Docker operations
    :return: True if successful, False otherwise
    """
    from src.core.process import get_compose_file_for_step, run_docker_compose_step
    
    logger.info("OSRM partition operation")
    
    # check for required intermediate files
    data_dir = os.getenv("OSRM_DATA_DIR", "./data")
    intermediate_dir = Path(os.path.join(data_dir, "intermediate"))
    osrm_region = os.getenv("OSRM_REGION", "rhode-island")
    osrm_region_latest = f"{osrm_region}-latest"
    required_file = intermediate_dir / f"{osrm_region_latest}.osrm.ebg"
    
    if not intermediate_dir.exists() or not required_file.exists():
        logger.error("required intermediate files not found for partition operation")
        logger.error(f"expected directory: {intermediate_dir}")
        logger.error(f"required file: {required_file}")
        logger.error("run extract operation first to create intermediate files")
        return False
    
    success = run_docker_compose_step("partition", timeout=timeout)
    cleanup_docker(get_compose_file_for_step("partition"))
    
    if success:
        logger.success("OSRM partition operation completed")
    else:
        logger.error("OSRM partition operation failed")
    
    return success


def customize_operation(storage: str, timeout: int) -> bool:
    """
    customize OSRM data to create final processed files.
    
    :param storage: Storage mode ("local" or "s3")
    :param timeout: Timeout in seconds for Docker operations
    :return: True if successful, False otherwise
    """
    from src.core.process import get_compose_file_for_step, run_docker_compose_step
    
    logger.info("OSRM customize operation")
    
    # check for required intermediate files
    data_dir = os.getenv("OSRM_DATA_DIR", "./data")
    intermediate_dir = Path(os.path.join(data_dir, "intermediate"))
    osrm_region = os.getenv("OSRM_REGION", "rhode-island")
    osrm_region_latest = f"{osrm_region}-latest"
    required_file = intermediate_dir / f"{osrm_region_latest}.osrm.ebg"
    
    if not intermediate_dir.exists() or not required_file.exists():
        logger.error("required intermediate files not found for customize operation")
        logger.error(f"expected directory: {intermediate_dir}")
        logger.error(f"required file: {required_file}")
        logger.error("run extract operation first to create intermediate files")
        return False
    
    success = run_docker_compose_step("customize", timeout=timeout)
    cleanup_docker(get_compose_file_for_step("customize"))
    
    if success and storage == "s3":
        logger.info("S3 mode: uploading processed data to S3")
        processed_dir = os.path.join(data_dir, "processed")
        if not upload_to_s3(processed_dir, "osrm/processed"):
            logger.error("failed to upload processed data to S3")
            return False
    
    if success:
        logger.success("OSRM customize operation completed")
    else:
        logger.error("OSRM customize operation failed")
    
    return success


# ------------------------------------------------------------------------------
# complete pipeline function
# ------------------------------------------------------------------------------

def complete_pipeline(
    storage_mode: str = "local",
    cleanup_intermediate: bool = False,
    timeout: int = 1800
) -> bool:
    """
    run complete OSRM preprocessing pipeline.
    
    :param storage_mode: "local" (keep all files local) or "s3" (upload after each step)
    :param cleanup_intermediate: If True, remove intermediate files after pipeline completes
    :param timeout: Timeout in seconds for Docker operations
    :return: True if successful, False otherwise
    """
    start_time = datetime.now()
    logger.info("starting OSRM complete pipeline")
    logger.info(f"storage mode: {storage_mode}")
    logger.info(f"started: {start_time}")
    
    try:
        logger.info("step 1: download OSM data")
        if not download_osm(storage_type=storage_mode):
            logger.error(f"failed to download OSM data with {storage_mode} storage")
            return False
        logger.success("step 1 completed: OSM data ready")
        
        logger.info("step 2: OSRM extract processing")
        if not extract_operation(storage=storage_mode, timeout=timeout):
            logger.error("OSRM extract processing failed")
            return False
        logger.success("step 2 completed: OSRM extraction finished")
        
        logger.info("step 3: OSRM partition processing")
        if not partition_operation(storage=storage_mode, timeout=timeout):
            logger.error("OSRM partition processing failed")
            return False
        logger.success("step 3 completed: OSRM partition finished")
        
        logger.info("step 4: OSRM customize processing")
        if not customize_operation(storage=storage_mode, timeout=timeout):
            logger.error("OSRM customize processing failed")
            return False
        logger.success("step 4 completed: OSRM customize finished")
        
        if cleanup_intermediate:
            logger.info("cleaning up intermediate pipeline data")
            cleanup_previous_step_data("complete-pipeline")
        
        end_time = datetime.now()
        duration = end_time - start_time
        
        logger.success("OSRM complete pipeline finished successfully")
        logger.info(f"started:  {start_time}")
        logger.info(f"finished: {end_time}")
        logger.info(f"duration: {duration}")
        logger.info("results:")
        logger.info("OSM data processed through full OSRM pipeline")
        if storage_mode == "s3":
            logger.info("all files uploaded to S3 storage")
        else:
            logger.info("server-ready files available in data/processed/")
        if cleanup_intermediate:
            logger.info("intermediate files cleaned up to save disk space")
        logger.info("next steps:")
        logger.info("deploy OSRM routing server using processed data")
        
        return True
        
    except KeyboardInterrupt:
        logger.warning("pipeline interrupted by user")
        return False
    except Exception as e:
        logger.error(f"pipeline failed with error: {e}")
        return False


# ------------------------------------------------------------------------------
# main function
# ------------------------------------------------------------------------------

def main(
    operation: str,
    storage: str,
    profile: str,
    timeout: int,
    retain_copy: bool,
    clean_up: bool
) -> None:
    """main entry point with multiple operation modes"""

    # load local environment variables
    load_dotenv()

    # determine what to run based on operation and clean_up flags
    if operation is None and clean_up:
        # case 4: skip all operations, cleanup only
        logger.info("cleanup-only mode: skipping all pipeline operations")
    elif operation is None and not clean_up:
        # case 1: run full pipeline
        operation = "complete-pipeline"
    # case 2 & 3: run specified operation (with or without cleanup after)
    
    # run operations if not in cleanup-only mode
    if not (operation is None and clean_up):
        # set up environment for OSRM processing
        os.environ["OSRM_PROFILE"] = profile
        
        if operation == "download":
            success = download_only(storage_type=storage)
        elif operation == "download-server-data":
            success = download_server_data()
        elif operation == "complete-pipeline":
            success = complete_pipeline(storage_mode=storage, cleanup_intermediate=not retain_copy, timeout=timeout)
        elif operation == "extract":
            success = extract_operation(storage=storage, timeout=timeout)
        elif operation == "partition":
            success = partition_operation(storage=storage, timeout=timeout)
        elif operation == "customize":
            success = customize_operation(storage=storage, timeout=timeout)
        else:
            logger.error(f"unknown operation: {operation}")
            success = False
        
        if success and not retain_copy and operation != "cleanup":
            logger.info("cleaning up data from previous pipeline step")
            cleanup_success = cleanup_previous_step_data(operation)
            if not cleanup_success:
                logger.warning("main operation succeeded but cleanup failed")
        
        if not success:
            sys.exit(1)
    
    # handle complete cleanup after operations if requested
    if clean_up:
        logger.info("performing complete cleanup of data directory")
        cleanup_success = complete_cleanup()
        if not cleanup_success:
            logger.error("cleanup failed")
            sys.exit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="OSRM preprocessing pipeline")
    parser.add_argument(
        "--operation",
        choices=["download", "extract", "partition", "customize", "complete-pipeline", "download-server-data"],
        default=None,
        help="operation to perform: download OSM data, individual OSRM processing steps, complete pipeline, or download server data from S3 (default: complete-pipeline)"
    )
    parser.add_argument(
        "--storage",
        choices=["local", "s3"],
        default="local",
        help="storage mode: local (all files stay local) or s3 (copy to S3 after each step) (default: local)"
    )
    parser.add_argument(
        "--profile",
        choices=["car", "foot", "bicycle"],
        default="car",
        help="OSRM routing profile (default: car)"
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=3600,
        help="timeout in seconds for Docker operations (default: 3600)"
    )
    parser.add_argument(
        "--retain-copy", "-r",
        action="store_true",
        help="retain data from previous pipeline steps (default: cleanup automatically)"
    )
    parser.add_argument(
        "--clean-up", "-c",
        action="store_true",
        help="completely delete all data files after operations (preserves .gitkeep files)"
    )
    
    args = parser.parse_args()
    main(
        operation=args.operation,
        storage=args.storage,
        profile=args.profile,
        timeout=args.timeout,
        retain_copy=args.retain_copy,
        clean_up=args.clean_up
    )

# ------------------------------------------------------------------------------
# end of main.py
# ------------------------------------------------------------------------------