"""Builds *_pb2 and *_pb2_grpc modules from a declaration that mirrors a .proto file.

The Docker images run protoc over proto/ and replace these modules. Host development imports them
as they are, so each one has to match its .proto exactly: same names, field numbers and types.
`stubs` gives the gRPC module the same Stub, Servicer and add_*_to_server names protoc writes.
"""

import grpc
from google.protobuf import descriptor_pb2, descriptor_pool
from google.protobuf.internal import builder

_Field = descriptor_pb2.FieldDescriptorProto
_SCALARS = {
    "string": _Field.TYPE_STRING,
    "bool": _Field.TYPE_BOOL,
    "int32": _Field.TYPE_INT32,
    "int64": _Field.TYPE_INT64,
    "double": _Field.TYPE_DOUBLE,
}


def _json_name(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def field(name: str, number: int, kind: str, repeated: bool = False) -> tuple:
    return name, number, kind, repeated


def build(namespace: dict, module: str, filename: str, package: str, messages: dict, services: dict) -> None:
    """`messages` maps a name to its fields. `services` maps a name to (method, input, output, streams)."""
    proto = descriptor_pb2.FileDescriptorProto(name=filename, package=package, syntax="proto3")
    for message_name, fields in messages.items():
        message = proto.message_type.add(name=message_name)
        for name, number, kind, repeated in fields:
            entry = message.field.add(
                name=name,
                number=number,
                json_name=_json_name(name),
                label=_Field.LABEL_REPEATED if repeated else _Field.LABEL_OPTIONAL,
            )
            if kind in _SCALARS:
                entry.type = _SCALARS[kind]
            else:
                entry.type = _Field.TYPE_MESSAGE
                entry.type_name = f".{package}.{kind}"
    for service_name, methods in services.items():
        service = proto.service.add(name=service_name)
        for name, request, response, streams in methods:
            service.method.add(
                name=name,
                input_type=f".{package}.{request}",
                output_type=f".{package}.{response}",
                server_streaming=streams,
            )
    descriptor = descriptor_pool.Default().AddSerializedFile(proto.SerializeToString())
    namespace["DESCRIPTOR"] = descriptor
    builder.BuildMessageAndEnumDescriptors(descriptor, namespace)
    builder.BuildTopDescriptorsAndMessages(descriptor, module, namespace)


def _unimplemented(self, request, context):
    context.set_code(grpc.StatusCode.UNIMPLEMENTED)
    context.set_details("Method not implemented!")
    raise NotImplementedError("Method not implemented!")


def stubs(namespace: dict, pb2, service_name: str) -> None:
    """Defines {service}Stub, {service}Servicer and add_{service}Servicer_to_server from pb2's descriptor."""
    service = pb2.DESCRIPTOR.services_by_name[service_name]
    full_name = service.full_name
    methods = [
        (
            method.name,
            getattr(pb2, method.input_type.name),
            getattr(pb2, method.output_type.name),
            method.server_streaming,
        )
        for method in service.methods
    ]

    def stub_init(self, channel):
        for name, request, response, streams in methods:
            open_call = channel.unary_stream if streams else channel.unary_unary
            setattr(
                self,
                name,
                open_call(
                    f"/{full_name}/{name}",
                    request_serializer=request.SerializeToString,
                    response_deserializer=response.FromString,
                ),
            )

    def add_to_server(servicer, server):
        handlers = {}
        for name, request, response, streams in methods:
            make = grpc.unary_stream_rpc_method_handler if streams else grpc.unary_unary_rpc_method_handler
            handlers[name] = make(
                getattr(servicer, name),
                request_deserializer=request.FromString,
                response_serializer=response.SerializeToString,
            )
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(full_name, handlers),))

    namespace[f"{service_name}Stub"] = type(f"{service_name}Stub", (), {"__init__": stub_init})
    namespace[f"{service_name}Servicer"] = type(
        f"{service_name}Servicer", (), {name: _unimplemented for name, *_rest in methods}
    )
    namespace[f"add_{service_name}Servicer_to_server"] = add_to_server
