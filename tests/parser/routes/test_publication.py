from __future__ import annotations


from deepdoc.source_metadata import endpoint_publication_decision


def test_camel_case_path_parameters_publishable():
    for path in ("/users/:userId", "/users/{userId}", "/users/<int:userId>"):
        assert endpoint_publication_decision(path, framework="express")[0], path


def test_camel_case_literal_segments_publishable():
    for path in (
        "/getUserProfile",
        "/api/v1/getUserProfile",
        "/users/getUserID",
        "/api/getUserProfile/:userId",
    ):
        assert endpoint_publication_decision(path, framework="express")[0], path


def test_uppercase_literal_segment_still_rejected():
    for path in ("/Users/list", "/Content-Type", "/API_KEY", "/x-Api-Key"):
        assert not endpoint_publication_decision(path, framework="express")[0], path
