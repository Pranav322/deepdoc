from __future__ import annotations


from deepdoc.source_metadata import endpoint_publication_decision


def test_camel_case_path_parameters_publishable():
    for path in ("/users/:userId", "/users/{userId}", "/users/<int:userId>"):
        assert endpoint_publication_decision(path, framework="express")[0], path


def test_uppercase_literal_segment_still_rejected():
    assert not endpoint_publication_decision("/Users/list")[0]
