#!/usr/bin/env python3
"""Main entry point for OSRM preprocessing pipeline."""

import argparse
import glob
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

from src.core.download_osm import download_osm
from src.core.process import cleanup_docker
from src.core.transfer import download_from_s3, upload_to_s3

load_dotenv()


# ------------------------------------------------------------------------------
# supporting functions
# ------------------------------------------------------------------------------

def cleanup_local_data() -> bool:
    """
    Remove all local data files but keep directory structure.
    
    :return: True if successful
    """
    raw_dir = os.getenv("DATA_RAW_DIR", "data/raw")
    intermediate_dir = os.getenv("DATA_INTERMEDIATE_DIR", "data/intermediate")
    processed_dir = os.getenv("DATA_PROCESSED_DIR", "data/processed")
    data_dirs = [raw_dir, intermediate_dir, processed_dir]
    total_removed = 0
    
    for data_dir in data_dirs:
        dir_path = Path(data_dir)
        if dir_path.exists():
            files = list(dir_path.glob("*"))
            for file_path in files:
                if file_path.is_file():
                    try:
                        file_size = file_path.stat().st_size
                        file_path.unlink()
                        total_removed += 1
                        logger.info(f"removed: {file_path} ({file_size:,} bytes)")
                    except Exception as e:
                        logger.warning(f"could not remove {file_path}: {e}")
            
            dir_path.mkdir(parents=True, exist_ok=True)
    
    logger.success(f"cleanup completed: {total_removed} files removed, directories preserved")
    return True


def cleanup_previous_step_data(operation: str) -> bool:
    """
    Remove data from previous pipeline step to save disk space.
    
    :param operation: Current operation being performed
    :return: True if successful, False otherwise
    """
    raw_dir = os.getenv("DATA_RAW_DIR", "data/raw")
    intermediate_dir = os.getenv("DATA_INTERMEDIATE_DIR", "data/intermediate")
    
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
    for dir_path_str in dirs_to_clean:
        dir_path = Path(dir_path_str)
        if dir_path.exists():
            try:
                file_count = sum(1 for _ in dir_path.glob("*") if _.is_file())
                shutil.rmtree(dir_path)
                total_removed += file_count
                logger.info(f"removed directory: {dir_path} ({file_count} files)")
            except Exception as e:
                logger.warning(f"could not remove directory {dir_path}: {e}")
    
    if total_removed > 0:
        logger.success(f"cleanup completed: {total_removed} files removed from previous step(s)")
    
    return True




def download_only(storage_type: str = "s3") -> bool:
    """
    Download OSM data only (original functionality).
    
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


def complete_pipeline(
    storage_mode: str = "local",
    cleanup_intermediate: bool = False
) -> bool:
    """
    Run complete OSRM preprocessing pipeline.
    
    :param storage_mode: "local" (keep all files local) or "s3" (upload after each step)
    :param cleanup_intermediate: If True, remove intermediate files after pipeline completes
    :return: True if successful, False otherwise
    """
    start_time = datetime.now()
    logger.info("OSRM complete pipeline started")
    logger.info(f"storage mode: {storage_mode}")
    logger.info(f"started: {start_time}")
    
    from src.core.process import get_compose_file_for_step, run_docker_compose_step
    
    try:
        logger.info("step 1: download OSM data")
        if not download_osm(storage_type=storage_mode):
            logger.error(f"failed to download OSM data with {storage_mode} storage")
            return False
        logger.success("step 1 completed: OSM data ready")
        
        logger.info("step 2: OSRM extract processing")
        if storage_mode == "s3":
            logger.info("S3 mode: downloading OSM data from S3 for extraction")
            osm_filename = os.getenv("OSM_FILENAME", "rhode-island-latest.osm.pbf")
            raw_dir = os.getenv("DATA_RAW_DIR", "data/raw")
            if not download_from_s3("osrm/raw", raw_dir, osm_filename):
                logger.error("failed to download OSM data from S3 for extraction")
                return False
        
        if not run_docker_compose_step("extract", timeout=1800):
            logger.error("OSRM extract processing failed")
            return False
        cleanup_docker(get_compose_file_for_step("extract"))
        logger.success("step 2 completed: OSRM extraction finished")
        
        logger.info("step 3: OSRM partition processing")
        if not run_docker_compose_step("partition", timeout=1800):
            logger.error("OSRM partition processing failed")
            return False
        cleanup_docker(get_compose_file_for_step("partition"))
        logger.success("step 3 completed: OSRM partition finished")
        
        logger.info("step 4: OSRM customize processing")
        if not run_docker_compose_step("customize", timeout=1800):
            logger.error("OSRM customize processing failed")
            return False
        cleanup_docker(get_compose_file_for_step("customize"))
        
        if storage_mode == "s3":
            logger.info("S3 mode: uploading final processed data to S3")
            processed_dir = os.getenv("DATA_PROCESSED_DIR", "data/processed")
            if not upload_to_s3(processed_dir, "osrm/processed"):
                logger.error("failed to upload processed files to S3")
                return False
        logger.success("step 4 completed: OSRM customize finished")
        
        if cleanup_intermediate:
            logger.info("cleaning up intermediate pipeline data")
            cleanup_previous_step_data("complete-pipeline")
        
        end_time = datetime.now()
        duration = end_time - start_time
        
        logger.success("complete pipeline finished successfully")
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


def download_server_data() -> bool:
    """
    Download OSRM processed data from S3 for server deployment.
    
    :return: True if successful, False otherwise
    """
    logger.info("downloading OSRM server data from S3")
    
    processed_dir = Path(os.getenv("DATA_PROCESSED_DIR", "data/processed"))
    processed_dir.mkdir(parents=True, exist_ok=True)
    
    processed_dir_str = os.getenv("DATA_PROCESSED_DIR", "data/processed")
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


# ------------------------------------------------------------------------------
# main function
# ------------------------------------------------------------------------------

def main(
    operation: str,
    storage: str,
    profile: str,
    timeout: int,
    clean_up: bool
) -> None:
    """Main entry point with multiple operation modes."""
    
    # Set up environment for OSRM processing
    os.environ["OSRM_PROFILE"] = profile
    
    if operation == "download":
        success = download_only(storage_type=storage)
    elif operation == "download-server-data":
        success = download_server_data()
    elif operation == "complete-pipeline":
        success = complete_pipeline(storage_mode=storage, cleanup_intermediate=clean_up)
    elif operation in ["extract", "partition", "customize"]:
        from src.core.process import get_compose_file_for_step, run_docker_compose_step
        
        success = True
        
        if operation == "extract" and storage == "s3":
            logger.info("S3 mode: downloading OSM data from S3 for extraction")
            osm_filename = os.getenv("OSM_FILENAME", "rhode-island-latest.osm.pbf")
            raw_dir = os.getenv("DATA_RAW_DIR", "data/raw")
            if not download_from_s3("osrm/raw", raw_dir, osm_filename):
                logger.error("failed to download OSM data from S3 for extraction")
                success = False
        elif operation in ["partition", "customize"]:
            intermediate_dir = Path(os.getenv("DATA_INTERMEDIATE_DIR", "data/intermediate"))
            osrm_region = os.getenv("OSRM_REGION", "rhode-island-latest")
            required_file = intermediate_dir / f"{osrm_region}.osrm.ebg"
            
            if not intermediate_dir.exists() or not required_file.exists():
                logger.error(f"required intermediate files not found for {operation} operation")
                logger.error(f"expected directory: {intermediate_dir}")
                logger.error(f"required file: {required_file}")
                logger.error("run extract operation first to create intermediate files")
                success = False
        
        if success:
            success = run_docker_compose_step(operation, timeout=timeout)
        
        cleanup_docker(get_compose_file_for_step(operation))
        
        if success and storage == "s3" and operation == "customize":
            logger.info("S3 mode: uploading processed data to S3")
            processed_dir = os.getenv("DATA_PROCESSED_DIR", "data/processed")
            if not upload_to_s3(processed_dir, "osrm/processed"):
                logger.error("failed to upload processed data to S3")
                success = False
    elif operation == "cleanup":
        success = cleanup_local_data()
    else:
        logger.error(f"unknown operation: {operation}")
        success = False
    
    if success and clean_up and operation != "cleanup":
        logger.info("cleaning up data from previous pipeline step")
        cleanup_success = cleanup_previous_step_data(operation)
        if not cleanup_success:
            logger.warning("main operation succeeded but cleanup failed")
    
    if not success:
        sys.exit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="OSRM preprocessing pipeline")
    parser.add_argument(
        "--operation",
        choices=["download", "extract", "partition", "customize", "complete-pipeline", "cleanup", "download-server-data"],
        default="download",
        help="operation to perform: download OSM data, individual OSRM processing steps, complete pipeline, cleanup, or download server data from S3"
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
        "--clean-up", "-c",
        action="store_true",
        help="remove data from previous pipeline step to save disk space"
    )
    
    args = parser.parse_args()
    main(
        operation=args.operation,
        storage=args.storage,
        profile=args.profile,
        timeout=args.timeout,
        clean_up=args.clean_up
    )

# ------------------------------------------------------------------------------
# end of main.py
# ------------------------------------------------------------------------------