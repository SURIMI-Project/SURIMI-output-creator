import logging
import shutil
import threading
from datetime import datetime
from pathlib import Path

from server.binary_reader import binary_reader
from server.s3_storage import S3_Storage
from server.surimi_output import OutputType, surimi_output
from surimi.v1 import simulation_pb2


_netcdf_lock = threading.Lock()


def process_experiment(experiment_id: str, end_date_time: datetime, simulation: simulation_pb2.Simulation):
    """Generate and upload output, retaining local files if processing fails."""
    experiment_dir = Path("experiments") / experiment_id
    experiment_path = experiment_dir / f"{experiment_id}.bin"
    logging.info(f"Processing experiment {experiment_id}")

    # netCDF4's underlying library is not safe for concurrent calls from gRPC threads.
    with _netcdf_lock:
        reader = binary_reader(str(experiment_path))
        output = surimi_output(simulation, str(experiment_dir), experiment_id, end_date_time, file_type=OutputType.NET_CDF)
        try:
            for record in reader:
                output.handle_message(record.message)
        except Exception:
            output._release_memory()
            raise
        output.finalise()

    if not S3_Storage.UploadFilesToS3(str(experiment_dir), f"output_creator/experiments/{experiment_id}"):
        raise RuntimeError(f"S3 upload failed for experiment {experiment_id}; local files were retained")

    shutil.rmtree(experiment_dir)
    logging.info(f"Deleted local experiment directory after successful S3 upload: {experiment_dir}")
    logging.info(f"Finished experiment {experiment_id}")
