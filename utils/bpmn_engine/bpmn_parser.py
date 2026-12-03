import typing

from utils.bpmn_engine.bpmn_model import BpmnModel
from utils.bpmn_engine.bpmn_types import *


class BpmnParser:
    def __init__(self, path_or_xml: str):
        self.model = BpmnModel(path_or_xml)

    def find_elements_by_tag(self, tag: str) -> typing.List[BpmnObject]:
        tag = "bpmn:" + tag.lstrip("bpmn:")
        results = []
        for element_id in self.model.elements:
            element = self.model.elements[element_id]
            if element.tag == tag:
                results.append(element)
        return results

    def find_element_by_id(self, element_id: str) -> typing.Optional[BpmnObject]:
        return self.model.elements.get(element_id)

    def _source_to_targets(self, source: BpmnObject) -> typing.List[BpmnObject]:
        flows = self.model.flow.get(source.id)
        if not flows:
            return []
        targets = []
        for flow in flows:
            target = self.model.elements.get(flow.target)
            if target:
                targets.append(target)
        return targets

    def _target_to_sources(self, target: BpmnObject) -> typing.List[BpmnObject]:
        flows = []
        for flow_id in self.model.flow:
            flows_ = self.model.flow.get(flow_id)
            for flow in flows_:
                if flow.target == target.id:
                    flows.append(flow)
        if not flows:
            return []

        sources = []
        for flow in flows:
            source = self.model.elements.get(flow.source)
            if source:
                sources.append(source)
        return sources

    def _go_forward(self, node: BpmnObject, tasks: dict, depth: int = 0):
        targets = self._source_to_targets(node)
        for target in targets:
            # print(" " * depth * 2, "->", target)
            if isinstance(target, ServiceTask):
                tasks[target.id] = target
                continue
            self._go_forward(target, tasks, depth + 1)

    def _go_backward(self, node: BpmnObject, tasks: dict, depth: int = 0):
        sources = self._target_to_sources(node)
        for source in sources:
            # print(" " * depth * 2, "->", source)
            if isinstance(source, ServiceTask):
                tasks[source.id] = source
                continue
            self._go_backward(source, tasks, depth + 1)

    def get_heads(self) -> typing.Dict[str, BpmnObject]:
        start_events = self.find_elements_by_tag("startEvent")
        if not start_events:
            return dict()
        start_event = start_events[0]
        heads = dict()
        self._go_forward(start_event, heads)
        return heads

    def get_tails(self) -> typing.Dict[str, BpmnObject]:
        end_events = self.find_elements_by_tag("endEvent")
        if not end_events:
            return dict()
        tails = dict()
        for end_event in end_events:
            self._go_backward(end_event, tails)
        return tails


if __name__ == '__main__':
    with open("../complex_graph.bpmn", 'rb') as f:
        text = f.read().decode("utf-8")
    parser = BpmnParser(text)
    print(parser.get_heads())
    print(parser.get_tails())
