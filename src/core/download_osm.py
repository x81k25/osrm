#!/usr/bin/env python3
"""download OSM data for OSRM processing with local or S3 storage"""

# standard library imports
import argparse
import os
import sys
import tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlretrieve

# third-party imports
from dotenv import load_dotenv
from loguru import logger

# local imports
from src.utils.s3_utils import S3Storage


# ------------------------------------------------------------------------------
# supporting functions
# ------------------------------------------------------------------------------

def download_osm(
    storage_type: str = "local", 
    s3_prefix: str = "osrm/raw"
) -> bool:
    """
    Download OSM data with option to store locally or in S3.
    
    :param storage_type: "local" or "s3"
    :param s3_prefix: S3 prefix for uploaded files (used if storage_type="s3")
    :return: True if successful, False otherwise
    """
    load_dotenv()
    
    osm_url = os.getenv("OSM_DOWNLOAD_URL")
    osrm_region = os.getenv("OSRM_REGION")
    
    if not osm_url or not osrm_region:
        logger.error("OSM_DOWNLOAD_URL and OSRM_REGION must be set in .env file")
        return False
    
    # derive filename from region
    osm_filename = f"{osrm_region}-latest.osm.pbf"
    
    if storage_type == "s3":
        temp_dir = tempfile.mkdtemp(prefix="osm_download_")
        data_dir = Path(temp_dir)
        logger.info(f"using temporary directory for S3 upload: {data_dir}")
    else:
        data_base_dir = os.getenv("OSRM_DATA_DIR", "./data")
        raw_dir = os.path.join(data_base_dir, "raw")
        data_dir = Path(raw_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"using local directory: {data_dir}")
    
    output_file = data_dir / osm_filename
    
    logger.info(f"downloading: {osm_url}")
    logger.info(f"temporary target: {output_file}")
    
    try:
        urlretrieve(osm_url, output_file)
    except URLError as e:
        logger.error(f"download failed: {e}")
        return False
    
    if not output_file.exists():
        logger.error("file not found after download")
        return False
    
    size_mb = output_file.stat().st_size / (1024 * 1024)
    logger.success(f"downloaded {size_mb:.2f} MB")
    
    if storage_type == "s3":
        logger.info("uploading to S3")
        try:
            storage = S3Storage()
            s3_key = f"{s3_prefix}/{osm_filename}"
            
            if storage.file_exists(s3_key):
                logger.info(f"file already exists in S3: {s3_key}, will overwrite")
            
            success = storage.upload_file(str(output_file), s3_key)
            
            output_file.unlink()
            if output_file.parent.name.startswith("osm_download_"):
                output_file.parent.rmdir()
            
            if success:
                logger.success(f"uploaded to S3: {s3_key}")
                
                files = storage.list_files(s3_prefix)
                logger.info(f"files in s3://{storage.bucket}/{s3_prefix}:")
                for file in files:
                    if file.startswith(s3_prefix):
                        logger.info(f"  - {file}")
            
            return success
            
        except Exception as e:
            logger.error(f"S3 upload failed: {e}")
            if output_file.exists():
                output_file.unlink()
            return False
    else:
        logger.success(f"file saved locally: {output_file}")
        return True


# ------------------------------------------------------------------------------
# main function
# ------------------------------------------------------------------------------

def main() -> None:
    """main entry point with CLI argument parsing"""
    parser = argparse.ArgumentParser(description="download OSM data for OSRM processing")
    parser.add_argument(
        "--storage",
        choices=["local", "s3"],
        default="local",
        help="storage destination: local filesystem or S3 (default: local)"
    )
    parser.add_argument(
        "--s3-prefix",
        default="osrm/raw",
        help="S3 prefix for uploaded files (default: osrm/raw)"
    )
    
    args = parser.parse_args()
    
    logger.info("starting OSM data download")
    logger.info(f"storage type: {args.storage}")
    if args.storage == "s3":
        logger.info(f"S3 prefix: {args.s3_prefix}")
    
    if not download_osm(storage_type=args.storage, s3_prefix=args.s3_prefix):
        sys.exit(1)


if __name__ == "__main__":
    main()

# ------------------------------------------------------------------------------
# end of download_osm.py
# ------------------------------------------------------------------------------