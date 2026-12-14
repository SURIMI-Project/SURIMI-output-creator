import json
from datetime import datetime
from pathlib import Path

import netCDF4
import numpy as np
from google.protobuf.json_format import ParseDict

from server.surimi_output import OutputType, surimi_output
from surimi.v1 import initialise_experiment_pb2


def test_yearly_biomass_total_includes_only_complete_years(tmp_path):
    # Arrange
    fixture_path = (
        Path(__file__).parent.parent
        / "grpc_messages"
        / "InitialiseExperiment"
        / "InitialiseExperiment.json"
    )
    request = ParseDict(
        json.loads(fixture_path.read_text(encoding="utf-8")),
        initialise_experiment_pb2.InitialiseExperimentRequest(),
    )
    request.simulation.start_date_time.FromDatetime(datetime(2020, 1, 1))
    request.simulation.geography.ncol = 1
    request.simulation.geography.nrow = 1

    output = surimi_output(
        request.simulation,
        str(tmp_path),
        request.experiment_id,
        datetime(2022, 4, 1),
        OutputType.NET_CDF,
    )
    monthly_variables = {
        "gross_catch_total_yearly": (output.gross_total_data, 10),
        "live_discards_total_yearly": (output.live_total_data, 20),
        "dead_discards_total_yearly": (output.dead_total_data, 30),
        "biomass_total_yearly": (output.biomass_total_data, 0),
        "price_yearly": (output.price_data, 40),
        "sales_value_yearly": (output.sales_value_data, 50),
    }
    expected_dimensions = {
        "gross_catch_total_yearly": ("year", "species", "fleet"),
        "live_discards_total_yearly": ("year", "species", "fleet"),
        "dead_discards_total_yearly": ("year", "species", "fleet"),
        "biomass_total_yearly": ("year", "species"),
        "price_yearly": ("year", "species", "market", "category"),
        "sales_value_yearly": ("year", "species", "fleet", "market"),
    }
    for data, offset in monthly_variables.values():
        data[:] = 1
        data[(slice(0, 12), 0) + (0,) * (data.ndim - 2)] = np.arange(1, 13) + offset
        data[(slice(12, 24), 0) + (0,) * (data.ndim - 2)] = np.arange(13, 25) + offset
        data[(5, 1) + (0,) * (data.ndim - 2)] = np.nan

    # Act
    output.finalise()

    # Assert
    with netCDF4.Dataset(output.output_location) as dataset:
        year_values = dataset.variables["year"][:]
        np.testing.assert_array_equal(year_values, [2020, 2021])
        for name, (_, offset) in monthly_variables.items():
            yearly_data = dataset.variables[name][:]
            assert dataset.variables[name].dimensions == expected_dimensions[name]
            assert yearly_data[0, 0, ...].flat[0] == 6.5 + offset
            assert yearly_data[1, 0, ...].flat[0] == 18.5 + offset
            assert np.isnan(yearly_data[0, 1, ...].flat[0])
