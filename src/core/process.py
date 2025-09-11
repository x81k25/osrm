#!/usr/bin/env python3
"""Docker processing operations for OSRM pipeline steps"""

# standard library imports
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

# third-party imports
from loguru import logger


# ------------------------------------------------------------------------------
# supporting functions
# ------------------------------------------------------------------------------

def get_docker_log_level() -> str:
    """
    Get the Docker logging level from environment variable.
    
    :return: Log level string (DEBUG, INFO, WARNING, ERROR)
    """
    return os.getenv("DOCKER_LOG_LEVEL", "INFO").upper()


def should_log_at_level(message_level: str) -> bool:
    """
    Check if a message should be logged based on configured log level.
    
    :param message_level: Message log level
    :return: True if message should be logged
    """
    levels = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3}
    configured_level = get_docker_log_level()
    
    return levels.get(message_level, 1) >= levels.get(configured_level, 1)

def get_compose_file_for_step(step: str) -> str:
    """
    Get the appropriate compose file for a given step.
    
    :param step: Processing step name
    :return: Docker compose file path
    """
    step_files = {
        "extract": "docker-compose.extract.yml",
        "partition": "docker-compose.partition.yml", 
        "customize": "docker-compose.customize.yml"
    }
    return step_files.get(step, f"docker-compose.{step}.yml")


def run_docker_compose_step(
    step: str,
    timeout: int = 1800
) -> bool:
    """
    Run a specific OSRM processing step.
    
    :param step: Processing step name
    :param timeout: Timeout in seconds
    :return: True if successful, False otherwise
    """
    compose_file = get_compose_file_for_step(step)
    service = f"osrm-{step}"
    return run_docker_compose(compose_file, service, timeout)


def run_docker_compose(
    compose_file: str,
    service: str,
    timeout: int = 1800
) -> bool:
    """
    Run a specific service from docker-compose file.
    
    :param compose_file: Path to docker-compose file
    :param service: Service name to run
    :param timeout: Timeout in seconds
    :return: True if successful, False otherwise
    """
    try:
        cmd = [
            "docker",
            "compose",
            "-f", compose_file,
            "up", service
        ]
        
        logger.info(f"running: {' '.join(cmd)}")
        logger.info(f"timeout: {timeout} seconds")
        
        # stream logs in real-time using Popen
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # merge stderr into stdout for unified streaming
            text=True,
            bufsize=1,  # line buffered
            universal_newlines=True,
            cwd=Path.cwd()
        )
        
        logger.info(f"Streaming logs from Docker service '{service}'...")
        
        # track container failures during streaming
        container_failed = False
        container_exit_code = None
        
        try:
            # stream output line by line
            for line in process.stdout:
                line = line.rstrip()
                if not line:
                    continue
                
                # parse and classify different types of log messages
                if f"{service}-1" in line and "|" in line:
                    # container application logs - extract message after pipe
                    raw_msg = line.split("|", 2)[-1].strip()
                    
                    # strip OSRM structured logging format: [timestamp] [level] message
                    # pattern: [2025-09-11T16:09:50.341101753] [info] Cells customization took...
                    osrm_log_pattern = r'^\[[\d\-T\.:]+\]\s*\[(?:debug|info|warn|warning|error|fatal)\]\s*'
                    log_msg = re.sub(osrm_log_pattern, '', raw_msg, flags=re.IGNORECASE).strip()
                    
                    # if no clean message after stripping, use original
                    if not log_msg:
                        log_msg = raw_msg
                    
                    # classify by log content
                    log_lower = log_msg.lower()
                    if any(keyword in log_lower for keyword in ['error', 'failed', 'exception', 'fatal']):
                        if should_log_at_level("ERROR"):
                            logger.error(f"[{service}] {log_msg}")
                    elif any(keyword in log_lower for keyword in ['warn', 'warning']):
                        if should_log_at_level("WARNING"):
                            logger.warning(f"[{service}] {log_msg}")
                    elif any(keyword in log_lower for keyword in ['info', 'processing', 'loading', 'writing']):
                        if should_log_at_level("INFO"):
                            logger.info(f"[{service}] {log_msg}")
                    else:
                        if should_log_at_level("DEBUG"):
                            logger.debug(f"[{service}] {log_msg}")
                        
                elif 'exited with code' in line.lower():
                    # container exit status - extract exit code (handle ANSI escape sequences)
                    # remove ANSI escape sequences for better parsing
                    clean_line = re.sub(r'\x1b\[[0-9;]*[mK]?', '', line.lower())
                    code_match = re.search(r'exited with code (\d+)', clean_line)
                    if code_match:
                        container_exit_code = int(code_match.group(1))
                        if container_exit_code == 0:
                            if should_log_at_level("INFO"):
                                logger.success(f"[docker] {line}")
                        else:
                            container_failed = True
                            if should_log_at_level("ERROR"):
                                logger.error(f"[docker] {line}")
                    else:
                        # fallback for unexpected exit message format
                        if 'code 0' not in clean_line:
                            container_failed = True
                        if should_log_at_level("ERROR"):
                            logger.error(f"[docker] {line}")
                
                elif any(keyword in line.lower() for keyword in ['created', 'started', 'done', 'pulling']):
                    # Docker Compose orchestration - informational
                    if should_log_at_level("DEBUG"):
                        logger.debug(f"[docker] {line}")
                    
                elif any(keyword in line.lower() for keyword in ['error', 'failed', 'exception']) and 'exited with code 0' not in line.lower():
                    # real errors from Docker Compose
                    if should_log_at_level("ERROR"):
                        logger.error(f"[docker] {line}")
                else:
                    # other messages - debug level
                    if should_log_at_level("DEBUG"):
                        logger.debug(f"[docker] {line}")
            
            # wait for process to complete with timeout
            try:
                returncode = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise subprocess.TimeoutExpired(cmd, timeout)
                
        except Exception as e:
            process.kill()
            process.wait()
            raise e
        
        # check for container failures first (higher priority than Docker Compose exit code)
        if container_failed:
            error_msg = f"Container '{service}' failed with exit code {container_exit_code or 'unknown'}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)
        
        # check Docker Compose process exit code
        if returncode == 0:
            logger.success(f"Docker service '{service}' completed successfully")
            return True
        else:
            error_msg = f"Docker service '{service}' failed with exit code {returncode}"
            logger.error(error_msg)
            raise RuntimeError(error_msg)
            
    except subprocess.TimeoutExpired:
        logger.error(f"Docker operation timed out after {timeout} seconds")
        raise RuntimeError(f"Docker operation timed out after {timeout} seconds")
    except FileNotFoundError:
        logger.error("docker compose command not found")
        raise RuntimeError("docker compose command not found")
    except RuntimeError:
        # re-raise RuntimeError exceptions (container failures, timeouts, etc.)
        raise
    except Exception as e:
        logger.error(f"Docker operation failed: {e}")
        raise RuntimeError(f"Docker operation failed: {e}")


def cleanup_docker(compose_file: str) -> bool:
    """
    Clean up docker-compose containers and networks.
    
    :param compose_file: Path to docker-compose file
    :return: True if successful, False otherwise
    """
    try:
        cmd = ["docker", "compose", "-f", compose_file, "down"]
        logger.info(f"cleaning up: {' '.join(cmd)}")
        
        result = subprocess.run(cmd, capture_output=True, text=True)
        
        if result.returncode == 0:
            logger.info("Docker cleanup completed")
            return True
        else:
            logger.warning(f"Docker cleanup had issues: {result.stderr}")
            return False
            
    except Exception as e:
        logger.error(f"Docker cleanup failed: {e}")
        return False


# ------------------------------------------------------------------------------
# main function
# ------------------------------------------------------------------------------

def main() -> bool:
    """
    Main entry point for processing operations.
    
    :return: True if successful, False otherwise
    """
    parser = argparse.ArgumentParser(
        description="Docker processing operations for OSRM pipeline"
    )
    parser.add_argument(
        "--step",
        choices=["extract", "partition", "customize", "all"],
        required=True,
        help="OSRM processing step to run"
    )
    parser.add_argument(
        "--compose-file",
        default="docker-compose.preprocessing.local.yml",
        help="Docker compose file to use (default: docker-compose.preprocessing.local.yml)"
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        help="timeout in seconds for Docker operations (default: 1800)"
    )
    parser.add_argument(
        "--no-cleanup",
        action="store_true",
        help="skip Docker cleanup after processing"
    )
    
    args = parser.parse_args()
    
    logger.info("OSRM processing step")
    logger.info(f"step: {args.step}")
    logger.info(f"compose file: {args.compose_file}")
    logger.info(f"timeout: {args.timeout}s")
    
    compose_path = Path(args.compose_file)
    if not compose_path.exists():
        logger.error(f"Docker compose file not found: {compose_path}")
        return False
    
    try:
        success = True
        
        if args.step in ["extract", "partition", "customize"]:
            success = run_docker_compose_step(args.step, args.timeout)
            
        elif args.step == "all":
            steps = ["extract", "partition", "customize"]
            for step in steps:
                logger.info(f"\nrunning {step} step")
                if not run_docker_compose_step(step, args.timeout):
                    success = False
                    break
        
        if not args.no_cleanup:
            if args.step == "all":
                for step in ["extract", "partition", "customize"]:
                    cleanup_docker(get_compose_file_for_step(step))
            else:
                cleanup_docker(get_compose_file_for_step(args.step))
        
        if success:
            logger.success(f"processing step '{args.step}' completed successfully")
            return True
        else:
            logger.error(f"processing step '{args.step}' failed")
            return False
            
    except KeyboardInterrupt:
        logger.warning("processing interrupted by user")
        if not args.no_cleanup:
            cleanup_docker(args.compose_file)
        return False
    except Exception as e:
        logger.error(f"processing operation failed: {e}")
        return False


if __name__ == "__main__":
    if not main():
        sys.exit(1)

# ------------------------------------------------------------------------------
# end of process.py
# ------------------------------------------------------------------------------