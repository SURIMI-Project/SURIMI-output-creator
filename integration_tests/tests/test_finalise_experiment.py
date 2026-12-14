import json
import threading
from concurrent import futures
from pathlib import Path

import grpc
import netCDF4
import pytest
from google.protobuf.json_format import ParseDict

from server.exception_metadata_interceptor import exception_metadata_interceptor
from server.output_creator_service import OutputCreatorService
from server.s3_storage import S3_Storage
from surimi.v1 import finalise_experiment_pb2, initialise_experiment_pb2, output_creator_service_pb2_grpc


@pytest.fixture
def grpc_service(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    experiments = {}
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2), interceptors=[exception_metadata_interceptor()])
    output_creator_service_pb2_grpc.add_OutputCreatorServiceServicer_to_server(
        OutputCreatorService(experiments, "test"), server
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    channel = grpc.insecure_channel(f"127.0.0.1:{port}")
    stub = output_creator_service_pb2_grpc.OutputCreatorServiceStub(channel)

    fixture_path = Path(__file__).parent.parent / "grpc_messages" / "InitialiseExperiment" / "InitialiseExperiment.json"
    request = ParseDict(json.loads(fixture_path.read_text(encoding="utf-8")), initialise_experiment_pb2.InitialiseExperimentRequest())
    request.simulation.geography.ncol = 1
    request.simulation.geography.nrow = 1
    request.end_date_time.CopyFrom(request.simulation.start_date_time)
    stub.InitialiseExperiment(request, timeout=10)

    yield stub, experiments, request.experiment_id

    channel.close()
    server.stop(0).wait()


def test_finalise_waits_for_netcdf_upload(grpc_service, monkeypatch):
    # Arrange
    stub, experiments, experiment_id = grpc_service
    upload_started = threading.Event()
    allow_upload = threading.Event()
    observed = {}

    def upload(source, destination):
        observed["upload_count"] = observed.get("upload_count", 0) + 1
        output_path = Path(source) / f"{experiment_id}.nc"
        with netCDF4.Dataset(output_path) as dataset:
            observed["dimensions"] = set(dataset.dimensions)
        observed["destination"] = destination
        upload_started.set()
        if not allow_upload.wait(20):
            raise TimeoutError("Test did not release upload")
        return True

    monkeypatch.setattr(S3_Storage, "UploadFilesToS3", upload)

    # Act
    response = stub.FinaliseExperiment.future(
        finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id=experiment_id), timeout=30
    )
    try:
        # Assert
        assert upload_started.wait(20)
        assert not response.done()
        assert not experiments[experiment_id].isFinalised

        # Act
        retry = stub.FinaliseExperiment.future(
            finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id=experiment_id), timeout=30
        )

        # Assert
        assert not retry.done()
    finally:
        # Act
        allow_upload.set()

    # Assert
    assert response.result(timeout=10).experiment_id == experiment_id
    assert retry.result(timeout=10).experiment_id == experiment_id
    assert observed["upload_count"] == 1
    assert "time" in observed["dimensions"]
    assert observed["destination"] == f"output_creator/experiments/{experiment_id}"
    assert experiments[experiment_id].isFinalised
    assert not Path("experiments", experiment_id).exists()


def test_finalise_reports_upload_failure_and_keeps_files(grpc_service, monkeypatch):
    # Arrange
    stub, experiments, experiment_id = grpc_service
    monkeypatch.setattr(S3_Storage, "UploadFilesToS3", lambda source, destination: False)

    # Act
    with pytest.raises(grpc.RpcError) as error:
        stub.FinaliseExperiment(finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id=experiment_id), timeout=30)

    # Assert
    assert error.value.code() == grpc.StatusCode.INTERNAL
    assert "S3 upload failed" in error.value.details()
    assert not experiments[experiment_id].isFinalised
    assert Path("experiments", experiment_id, f"{experiment_id}.bin").exists()
    assert Path("experiments", experiment_id, f"{experiment_id}.nc").exists()

    # Act
    monkeypatch.setattr(S3_Storage, "UploadFilesToS3", lambda source, destination: True)
    response = stub.FinaliseExperiment(
        finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id=experiment_id), timeout=30
    )

    # Assert
    assert response.experiment_id == experiment_id
    assert experiments[experiment_id].isFinalised
    assert not Path("experiments", experiment_id).exists()


def test_finalise_reports_generation_failure(grpc_service, monkeypatch):
    # Arrange
    stub, experiments, experiment_id = grpc_service

    def fail_generation(*args, **kwargs):
        raise ValueError("NetCDF generation failed")

    monkeypatch.setattr("server.netcdf_worker_main.surimi_output", fail_generation)

    # Act
    with pytest.raises(grpc.RpcError) as error:
        stub.FinaliseExperiment(finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id=experiment_id), timeout=30)

    # Assert
    assert error.value.code() == grpc.StatusCode.INTERNAL
    assert "NetCDF generation failed" in error.value.details()
    assert not experiments[experiment_id].isFinalised
    assert Path("experiments", experiment_id, f"{experiment_id}.bin").exists()


def test_finalise_unknown_experiment_is_invalid_argument(grpc_service):
    # Arrange
    stub, _, _ = grpc_service

    # Act
    with pytest.raises(grpc.RpcError) as error:
        stub.FinaliseExperiment(finalise_experiment_pb2.FinaliseExperimentRequest(experiment_id="unknown"), timeout=10)

    # Assert
    assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT
