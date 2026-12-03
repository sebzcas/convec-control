

SYSTEM_VARS = {"_frontend_url": "http://localhost:9001"}
DS = {
    "airtable": {"type": "http-connector", "url": "http://0.0.0.0:8082"},
    "notification": {"type": "http-connector", "url": "http://0.0.0.0:8081"},
    "pdf": {"type": "http-connector", "url": "http://0.0.0.0:8083"},
}
NS = {
    "bpmn": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "camunda": "http://camunda.org/schema/1.0/bpmn",
}

BPMN_MAPPINGS = dict()


def _bpmn_tag(tag):
    def wrap(obj):
        obj.tag = tag
        BPMN_MAPPINGS[tag] = obj
        return obj
    return wrap


class BpmnObject(object):
    def __init__(self):
        self.id = None
        self.name = None
        self.type = None
        self.topic = None

    def __repr__(self):
        postfixes = dict()
        if self.type:
            postfixes["type"] = self.type
        if self.topic:
            postfixes["topic"] = self.topic
        postfix = ", ".join([f"{k}={postfixes[k]}" for k in postfixes if postfixes[k]])
        return f"{type(self).__name__}({self.name or self.id})" + (f":{{{postfix}}}" if postfixes else "")

    def to_json(self):
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "topic": self.topic
        }

    def parse(self, element):
        self.id = element.attrib["id"]
        self.name = element.attrib.get("name")
        self.type = element.attrib.get(f"{{{NS['camunda']}}}type")
        self.topic = element.attrib.get(f"{{{NS['camunda']}}}topic")


@_bpmn_tag("bpmn:process")
class Process(BpmnObject):
    def __init__(self):
        self.is_main_in_collaboration = None
        BpmnObject.__init__(self)

    def parse(self, element):
        super(Process, self).parse(element)
        # Extensions should exist only if it's Collaboration diagram
        self.name = element.attrib["name"]
        if element.find(".bpmn:extensionElements", NS):
            ext = element.find(".bpmn:extensionElements", NS)
            for p in ext.findall(".//camunda:property", NS):
                # Find property is_main
                if p.attrib["name"] == "is_main" and p.attrib["value"] == "True":
                    self.is_main_in_collaboration = True


@_bpmn_tag("bpmn:sequenceFlow")
class SequenceFlow(BpmnObject):
    def __init__(self):
        self.source = None
        self.target = None
        self.condition = None
        BpmnObject.__init__(self)

    def parse(self, element):
        super(SequenceFlow, self).parse(element)
        self.source = element.attrib["sourceRef"]
        self.target = element.attrib["targetRef"]
        for c in element.findall("bpmn:conditionExpression", NS):
            self.condition = c.text

    def __repr__(self):
        condition = f" w. {len(self.condition)} con. " if self.condition else ""
        return f"{type(self).__name__}({self.id}): {self.source} -> {self.target}{condition}"

    pass


@_bpmn_tag("bpmn:task")
class Task(BpmnObject):
    def __init__(self):
        self.tag = None
        BpmnObject.__init__(self)

    def parse(self, element):
        super(Task, self).parse(element)

    def get_info(self):
        return {"type": self.tag}


@_bpmn_tag("bpmn:manualTask")
class ManualTask(Task):
    pass


@_bpmn_tag("bpmn:userTask")
class UserTask(Task):
    def __init__(self):
        self.form_fields = dict()
        self.documentation = ""
        Task.__init__(self)

    def parse(self, element):
        super(UserTask, self).parse(element)
        for f in element.findall(".//camunda:formField", NS):
            form_field_properties_dict = dict()
            form_field_validations_dict = dict()

            self.form_fields[f.attrib["id"]] = dict()
            self.form_fields[f.attrib["id"]]["type"] = f.attrib["type"]
            if "label" in f.attrib:
                self.form_fields[f.attrib["id"]]["label"] = f.attrib["label"]
            else:
                self.form_fields[f.attrib["id"]]["label"] = ""

            for p in f.findall(".//camunda:property", NS):
                form_field_properties_dict[p.attrib["id"]] = parse_expression(p.attrib["value"], SYSTEM_VARS | DS)

            for v in f.findall(".//camunda:constraint", NS):
                form_field_validations_dict[v.attrib["name"]] = v.attrib["config"]

            self.form_fields[f.attrib["id"]]["validation"] = form_field_validations_dict
            self.form_fields[f.attrib["id"]]["properties"] = form_field_properties_dict

        for d in element.findall(".//bpmn:documentation", NS):
            self.documentation = d.text

    def get_info(self):
        info = super(UserTask, self).get_info()
        return {
            **info,
            "form_fields": self.form_fields,
            "documentation": self.documentation,
        }


@_bpmn_tag("bpmn:serviceTask")
class ServiceTask(Task):
    def __init__(self):
        self.properties_fields = dict()
        self.input_variables = dict()
        self.output_variables = dict()
        self.connector_fields = {
            "connector_id": "",
            "input_variables": dict(),
            "output_variables": dict(),
        }
        Task.__init__(self)

    def parse(self, element):
        super(ServiceTask, self).parse(element)

        data_sources = DS
        for ee in element.findall(".//bpmn:extensionElements", NS):
            # Find direct children inputOutput, Input/Output tab in Camunda
            self._parse_input_output_variables(
                ee, self.input_variables, self.output_variables
            )
            # Find connector data, Connector tab in Camunda
            for con in ee.findall(".camunda:connector", NS):
                self._parse_input_output_variables(
                    con,
                    self.connector_fields["input_variables"],
                    self.connector_fields["output_variables"],
                )
                connector_id = con.find("camunda:connectorId", NS).text
                if connector_id in data_sources:
                    ds = data_sources[connector_id]
                    self.connector_fields["connector_id"] = ds["type"]
                    self.connector_fields["input_variables"]["base_url"] = ds["url"]

    def _parse_input_output_variables(self, element, input_dict, output_dict):
        for io in element.findall(".camunda:inputOutput", NS):
            for in_param in io.findall(".camunda:inputParameter", NS):
                self._parse_input_output_parameters(in_param, input_dict)
            for out_param in io.findall(".camunda:outputParameter", NS):
                self._parse_input_output_parameters(out_param, output_dict)

    def _parse_input_output_parameters(self, element, dictionary):
        _ = self
        if element.findall(".camunda:list", NS):
            helper_list = []
            for lv in element.find("camunda:list", NS):
                helper_list.append(lv.text) if lv.text else ""
            dictionary[element.attrib["name"]] = helper_list
        elif element.findall(".camunda:map", NS):
            helper_dict = dict()
            for mv in element.find("camunda:map", NS):
                helper_dict[mv.attrib["key"]] = mv.text
            dictionary[element.attrib["name"]] = helper_dict
        elif element.findall(".camunda:script", NS):
            # script not supported
            pass
        else:
            dictionary[element.attrib["name"]] = element.text if element.text else ""


@_bpmn_tag("bpmn:sendTask")
class SendTask(ServiceTask):
    def parse(self, element):
        super(SendTask, self).parse(element)


@_bpmn_tag("bpmn:callActivity")
class CallActivity(Task):
    def __init__(self):
        self.deployment = False
        self.called_element = ""
        Task.__init__(self)

    def parse(self, element):
        super(CallActivity, self).parse(element)
        if element.attrib.get("calledElement"):
            self.called_element = element.attrib["calledElement"]
        if (
            element.attrib.get(f"{{{NS['camunda']}}}calledElementBinding")
            and element.attrib.get(f"{{{NS['camunda']}}}calledElementBinding")
            == "deployment"
        ):
            self.deployment = True


@_bpmn_tag("bpmn:businessRule")
class BusinessRule(ServiceTask):
    def __init__(self):
        self.decision_ref = None
        ServiceTask.__init__(self)

    def parse(self, element):
        super(BusinessRule, self).parse(element)


@_bpmn_tag("bpmn:event")
class Event(BpmnObject):
    pass


@_bpmn_tag("bpmn:startEvent")
class StartEvent(Event):
    pass


@_bpmn_tag("bpmn:endEvent")
class EndEvent(Event):
    pass


@_bpmn_tag("bpmn:gateway")
class Gateway(BpmnObject):
    def __init__(self):
        self.incoming = None
        self.outgoing = None
        BpmnObject.__init__(self)

    def parse(self, element):
        self.incoming = len(element.findall("bpmn:incoming", NS))
        self.outgoing = len(element.findall("bpmn:outgoing", NS))
        super(Gateway, self).parse(element)


@_bpmn_tag("bpmn:parallelGateway")
class ParallelGateway(Gateway):
    def add_token(self):
        self.incoming -= 1


@_bpmn_tag("bpmn:exclusiveGateway")
class ExclusiveGateway(Gateway):
    def __init__(self):
        self.default = False
        super(ExclusiveGateway, self).__init__()

    def parse(self, element):
        self.default = (
            element.attrib["default"] if "default" in element.attrib else None
        )
        super(ExclusiveGateway, self).parse(element)


class SafeDict(dict):
    def __missing__(self, key):
        return "${" + key + "}"


def parse_expression(expression, process_variables):
    if (key := expression.replace("${", "").replace("}", "")) in process_variables:
        return process_variables[key]
    return expression.replace("${", "{").format_map(SafeDict(process_variables))


if __name__ == "__main__":
    test = "___${a[nice]}___"
    print(parse_expression(test, {"a": {"nice": ["OK"]}}))
