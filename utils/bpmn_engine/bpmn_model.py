import types
import xml.etree.ElementTree
import collections
import os

from utils.bpmn_engine.bpmn_types import *


class BpmnModel:
    def __init__(self, path_or_xml: str):
        if os.path.isfile(path_or_xml):
            with open(path_or_xml, "rb") as f:
                self.rawtext = f.read().decode("utf-8")
            self.model_path = path_or_xml
        else:
            self.rawtext = path_or_xml
            self.model_path = None
        model_root = xml.etree.ElementTree.fromstring(self.rawtext)

        self.elements = dict()
        self.flow = collections.defaultdict(list)
        self.instances = dict()
        self.process_elements = dict()
        self.subprocesses = dict()
        self.main_process = types.SimpleNamespace()

        self.service_tasks = dict()
        self.events = dict()

        processes = model_root.findall("bpmn:process", NS)
        for process in processes:
            p = BPMN_MAPPINGS["bpmn:process"]()
            p.parse(process)
            self.process_elements[p.id] = dict()
            self.main_process.name = p.name
            self.main_process.id = p.id
            # Parse all elements in the process
            for tag, _type in BPMN_MAPPINGS.items():
                for e in process.findall(f"{tag}", NS):
                    t = _type()
                    t.parse(e)
                    if isinstance(t, CallActivity):
                        self.subprocesses[t.called_element] = t.deployment
                    if isinstance(t, SequenceFlow):
                        self.flow[t.source].append(t)
                    if isinstance(t, ExclusiveGateway):
                        if t.default:
                            self.elements[t.default].default = True

                    if isinstance(t, ServiceTask):
                        self.service_tasks[t.id] = t
                    if isinstance(t, Event):
                        self.events[t.id] = t

                    self.elements[t.id] = t
                    self.process_elements[p.id][t.id] = t
        # Check if there is single deployment subprocess
        for k, v in self.subprocesses.items():
            if v:
                self.handle_deployment_subprocesses()
                break

    # Takes model_path needed for deployed subprocess
    def handle_deployment_subprocesses(self):
        if not self.model_path:
            return

        models_directory = self.model_path.split("/")[:-1]
        models_directory = "/".join(models_directory) + "/"

        other_models_list = []

        for m in os.listdir(models_directory):
            if models_directory + m == self.model_path:
                continue
            other_model = BpmnModel(models_directory + m)
            other_models_list.append(other_model)
        for other_model in other_models_list:
            for subprocess_key in self.subprocesses.keys():
                for process_key in other_model.process_elements.keys():
                    if subprocess_key == process_key:
                        self.subprocesses[subprocess_key] = other_model.model_path

    def to_json(self) -> dict:
        return {
            "model_path": self.model_path,
            "main_process": self.main_process.__dict__,
            "tasks": [x.to_json() for x in self.elements.values() if isinstance(x, UserTask)],
            "instances": [i.id for i in self.instances.values()],
        }
