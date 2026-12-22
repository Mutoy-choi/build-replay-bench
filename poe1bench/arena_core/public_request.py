"""Strict integer schema validation for synthetic tool inputs."""

from jsonschema import Draft7Validator, validators

IntegerToolValidator = validators.extend(
    Draft7Validator,
    type_checker=Draft7Validator.TYPE_CHECKER.redefine("integer", lambda _, value: type(value) is int),
)
