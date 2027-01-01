import paho.mqtt.client as paho
import tkinter.messagebox as msgbox
import tkinter as tk
from tkinter import ttk
from tkinter import scrolledtext
import configparser
import datetime
import threading
import platform
import requests
import asyncio
import time
import json
import sys
import os

from PowerPakPythonAPI import powerPakPython

sys.path.insert(1, os.path.join(os.path.dirname(__file__), "omada-api"))
from omada import Omada

ZIGBEE_TRANSFORMATIONS = {
    "Power": "on",
    "ActivePower": "power",
    "RMSVoltage": "voltage",
    "RMSCurrent": "current",
    "RMSPower": "power"
}

TASMOTA_TRANSFORMATIONS = {
    "Power": "power",
    "Voltage": "voltage",
    "Current": "current",
    "POWER": "on"
}

OMADA_MQTT_TRANSFORMATIONS = {
    "tpPoePortStatus": "on",
    "tpPoePower": "power",
    "tpPoeCurrent": "current",
    "tpPoeVoltage": "voltage"
}

class App(tk.Tk):

    last_snmp_mqtt = None
    last_zigbee_mqtt = None
    last_tasmota_mqtt = None
    last_telnet_mqtt = None

    def __init__(self, config_path, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.config_path = config_path

        print("moshi moshi")

        self.title("Power Buttons v5.0")
        self.protocol("WM_DELETE_WINDOW", self._on_closing)
        if platform.system() == "Windows":
            self.iconbitmap(os.path.join(os.path.dirname(__file__), "Assets", "icon.ico"))
        else:
            self.img_icon = tk.PhotoImage(file = os.path.join(os.path.dirname(__file__), "Assets", "icon.png"))
            self.iconphoto(False, self.img_icon)

        self.config = configparser.RawConfigParser()
        self.config.optionxform = str
        self.config.read(config_path)

        self.mqttc = paho.Client("PowerButtonsGUI", clean_session = True)

        self.mqttc.on_connect = self._on_connect_cb
        self.mqttc.on_message = self._on_message_cb

        self.mqttc.username_pw_set(self.config["zigbee"]["mqtt_username"], password = self.config["zigbee"]["mqtt_password"])
        self.mqttc.connect(self.config["zigbee"]["mqtt_host"], 1883, 60)

        self.img_green = tk.PhotoImage(file = os.path.join(os.path.dirname(__file__), "Assets", "green.png"))
        self.img_yellow = tk.PhotoImage(file = os.path.join(os.path.dirname(__file__), "Assets", "yellow.png"))
        self.img_red = tk.PhotoImage(file = os.path.join(os.path.dirname(__file__), "Assets", "red.png"))

        self.devices = {}
        self.device_widgets = {}
        self.device_types = {}
        self.tasmota_ips = {}
        self.telnet_names = {}

        for friendlyname in self.config["zigbee"]["friendlynames"].split(","):
            self.devices[friendlyname] = {
                field: None
                for field in ZIGBEE_TRANSFORMATIONS.values()
            }
            type_ = "Zigbee MQTT"
            self.device_widgets[friendlyname] = DeviceButtonWidget(self, friendlyname, type_)
            self.device_widgets[friendlyname].pack(fill = tk.BOTH, expand = True)
            self.device_types[friendlyname] = type_

        for ip in self.config["tasmota"]["plugs"].split(","):
            try:
                friendlyname = send_raw_tasmota_http(ip, self.config["tasmota"]["password"], "Topic")["Topic"]
            except requests.exceptions.ConnectionError:
                print("Couldnt find %s" % ip)
                continue

            self.devices[friendlyname] = {
                field: None
                for field in TASMOTA_TRANSFORMATIONS.values()
            }
            type_ = "Tasmota HTTP"
            self.device_widgets[friendlyname] = DeviceButtonWidget(self, friendlyname, type_)
            self.device_widgets[friendlyname].pack(fill = tk.BOTH, expand = True)
            self.device_types[friendlyname] = type_
            self.tasmota_ips[friendlyname] = ip

        for i in self.config["telnet"]["ports"].split(","):
            pdu_host, pdu_port = i.split(":")
            type_ = "Telnet"
            self.device_widgets[i] = DeviceButtonWidget(self, i, type_)
            self.device_widgets[i].pack(fill = tk.BOTH, expand = True)
            self.device_types[i] = type_
            

        self.omada_ports = {}
        self.omada_cache = {}
        for profile in self.config["omada_profile_ports"].keys():
            self.devices[profile] = {
                field: None
                for field in OMADA_MQTT_TRANSFORMATIONS.values()
            }
            type_ = "Omada SNMP"
            self.device_widgets[profile] = DeviceButtonWidget(self, profile, type_)
            self.device_widgets[profile].pack(fill = tk.BOTH, expand = True)
            self.device_types[profile] = type_
            for v in self.config["omada_profile_ports"][profile].split(","):
                self.omada_ports[tuple(v.split(":"))] = profile
            self.omada_cache[profile] = {}

        ttk.Separator(self, orient = tk.HORIZONTAL).pack(expand = True, fill = tk.BOTH)
        self.text = scrolledtext.ScrolledText(self, height=8)
        self.text.configure(state = tk.DISABLED)
        self.text.configure(
            font = ("Consolas", 8), 
            fg = "green", 
            bg = "#282C34", 
            insertbackground = "white"
        )
        self.text.pack(expand = True, fill = tk.BOTH)
        ttk.Separator(self, orient = tk.HORIZONTAL).pack(expand = True, fill = tk.BOTH)
        self.bottom_widget = BottomWidget(self)
        self.bottom_widget.pack(expand = True, fill = tk.BOTH)
        self.resizable(False, False)

        self.mqtt_thread = threading.Thread(target = self._mqtt_thread_func)
        self.mqtt_thread.start()


    def update_omada_entry(self, profile, ports):
        self.devices[profile] = {
            "power": sum([v["power"] for v in ports.values()]),
            "current": sum([v["current"] for v in ports.values()]),
            "voltage": None,
            "num_on": 0,
            "on": None
        }
        for on_device in [v["on"] for v in ports.values()]:
            if on_device:
                self.devices[profile]["num_on"] += 1
        if len(ports.values()) > 0:
            self.devices[profile]["voltage"] = sum([v["voltage"] for v in ports.values()]) / len(ports.values())
        if self.devices[profile]["num_on"] > 0:
            self.devices[profile]["on"] = True
        else:
            self.devices[profile]["on"] = False
        
        # print(profile, self.devices[profile])
        self.device_widgets[profile].update()

    def _on_connect_cb(self, mqtt, userdata, flags, rc):
        print("Connected to broker")
        self.mqttc.subscribe(self.config["zigbee"]["tasmota_topic"])
        self.mqttc.subscribe(self.config["zigbee"]["snmp_topic"])
        self.mqttc.subscribe(self.config["zigbee"]["tasmotaplug_topic"])
        self.mqttc.subscribe(self.config["telnet"]["mqtt_topic"])

    def _on_message_cb(self, mqtt, userdata, msg):
        # print('Topic: {0} | Message: {1}'.format(msg.topic, msg.payload.decode()))
        topic_s = msg.topic.split("/")
        msg_j = json.loads(msg.payload.decode())

        self.text.configure(state = tk.NORMAL)
        self.text.insert(tk.END, "%s\t%s\n" % (msg.topic, msg.payload.decode()))
        self.text.see(tk.END)
        self.text.configure(state = tk.DISABLED)
    
        if topic_s[1] == "SwitchSNMP":
            self.last_snmp_mqtt = datetime.datetime.now()
            # handle POE SNMP shit
            switch_host = topic_s[2]
            switch_port = topic_s[3]

            if (switch_host, switch_port) in self.omada_ports.keys():
                profile = self.omada_ports[(switch_host, switch_port)]

                self.omada_cache[profile][(switch_host, switch_port)] = switch_mqtt_to_fields(msg_j)

                # update too
                self.update_omada_entry(profile, self.omada_cache[profile])

        elif topic_s[1] == "TasmotaZigbee":
            self.last_zigbee_mqtt = datetime.datetime.now()
            # handle tasmota plug shit
            msg_j = msg_j["ZbReceived"][list(msg_j["ZbReceived"].keys())[0]]
            if msg_j["Name"] in self.devices.keys():
                for k, v in msg_j.items():
                    if k in ZIGBEE_TRANSFORMATIONS.keys():
                        self.devices[msg_j["Name"]][ZIGBEE_TRANSFORMATIONS[k]] = v
                
                # print(self.devices)
                self.device_widgets[msg_j["Name"]].update()

        elif topic_s[1] == "TasmotaPlug":
            self.last_tasmota_mqtt = datetime.datetime.now()
            friendlyname = topic_s[2]

            # if friendlyname not in self.tasmota_ips.values():
            #     print("I don't know about the plug with the name %s" % friendlyname)
            try:
                report = tasmota_query_to_fields(msg_j["ENERGY"] | send_raw_tasmota_http(
                    self.tasmota_ips[friendlyname], self.config["tasmota"]["password"], "Power"
                ))
            except (requests.exceptions.ConnectTimeout, ConnectionError, requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout):
                print("Timed out on requesting %s" % friendlyname)
                return
            self.devices[friendlyname] = report
            self.device_widgets[friendlyname].update()

        elif topic_s[1] == "PDUTelnet":
            self.last_telnet_mqtt = datetime.datetime.now()
            pdu_host = topic_s[2]
            pdu_port = topic_s[3]
            internal_name = "%s:%s" % (pdu_host, pdu_port)
            if internal_name not in self.device_widgets.keys():
                return
            
            msg_j["voltage"] = None
            port_name = "%s.%s" % (msg_j["pdu_name"], msg_j["port_name"])
            self.device_widgets[internal_name].update_name(port_name)
            self.devices[internal_name] = msg_j
            self.device_widgets[internal_name].update()

            self.telnet_names[port_name] = (pdu_host, int(pdu_port))

    def _mqtt_thread_func(self):
        self.mqttc.loop_forever()
    
    def _on_closing(self):
        # self.omada_client.logout()
        # print("Omada disconnected")
        self.mqttc.disconnect()
        print("MQTT client disconnected")
        self.destroy()

class BottomWidget(tk.Frame):
    
    update_in_sec = 29

    def __init__(self, parent:App):
        tk.Frame.__init__(self, parent)
        self.parent = parent

        self.lbl_last_telnet = ttk.Label(self, text = "Telnet MQTT: Never")
        self.lbl_last_telnet.pack(side = tk.RIGHT, padx = 5, pady = 5)

        self.lbl_last_tasmota = ttk.Label(self, text = "Tasmota MQTT: Never")
        self.lbl_last_tasmota.pack(side = tk.RIGHT, padx = 5, pady = 5)

        self.lbl_last_zigbee = ttk.Label(self, text = "Zigbee MQTT: Never")
        self.lbl_last_zigbee.pack(side = tk.RIGHT, padx = 5, pady = 5)

        self.lbl_last_snmp = ttk.Label(self, text = "SNMP MQTT: Never")
        self.lbl_last_snmp.pack(side = tk.RIGHT, padx = 5, pady = 5)

        self.after(1000, self._after)

    def _after(self):
        if self.parent.last_telnet_mqtt is not None:
            self.lbl_last_telnet.configure(text = "Telnet MQTT: %is" % (datetime.datetime.now() - self.parent.last_telnet_mqtt).seconds)
            
        if self.parent.last_tasmota_mqtt is not None:
            self.lbl_last_tasmota.configure(text = "Tasmota MQTT: %is" % (datetime.datetime.now() - self.parent.last_tasmota_mqtt).seconds)

        if self.parent.last_snmp_mqtt is not None:
            self.lbl_last_snmp.configure(text = "SNMP MQTT: %is" % (datetime.datetime.now() - self.parent.last_snmp_mqtt).seconds)

        if self.parent.last_zigbee_mqtt is not None:
            self.lbl_last_zigbee.configure(text = "Zigbee MQTT: %is" % (datetime.datetime.now() - self.parent.last_zigbee_mqtt).seconds)

        self.after(1000, self._after)

class DeviceButtonWidget(tk.Frame):
    def __init__(self, parent:App, devicename, method):
        tk.Frame.__init__(self, parent)
        self.devicename = devicename
        self.method = method
        self.parent = parent
        
        if method == "Omada SNMP":
            self.btn_img = ttk.Label(self, image = self.parent.img_yellow, text = "?", compound = tk.LEFT)
        else:
            self.btn_img = ttk.Label(self, image = self.parent.img_yellow)
            
        self.btn_img.pack(side = tk.LEFT, padx = 5, pady = 5, fill = tk.BOTH, expand = True)

        self.lbl_name = tk.Label(self, text = devicename, font = "-weight bold")
        self.lbl_name.pack(side = tk.LEFT, fill = tk.BOTH, expand = True)

        self.lbl_details = tk.Label(self, text = "?W ?A ?V")
        self.lbl_details.pack(side = tk.LEFT, padx = 5, pady = 5, fill = tk.BOTH, expand = True)

        self.lbl_method = tk.Label(self, text = method)
        self.lbl_method.pack(side = tk.RIGHT, padx = 5, pady = 5, fill = tk.BOTH, expand = True)

        self.btn_off = ttk.Button(self, text = "Off", command = lambda: self.set_power("off"))
        self.btn_off.pack(side = tk.RIGHT, padx = 5, pady = 5, fill = tk.X, expand = True)

        self.btn_on = ttk.Button(self, text = "On",  command = lambda: self.set_power("on"))
        self.btn_on.pack(side = tk.RIGHT, padx = 5, pady = 5, fill = tk.X, expand = True)

        if self.devicename in self.parent.config["tasmota"]["disabled"].split(","):
            self.btn_on.config(state = tk.DISABLED)
            self.btn_off.config(state = tk.DISABLED)

    def update_name(self, new_name):
        self.lbl_name.configure(text = new_name)

    def set_power(self, set_to):
        if set_to == "on":
            payload = "1"
        elif set_to == "off":
            payload = "0"
            
        if self.method == "Tasmota HTTP":
            send_raw_tasmota_http(self.parent.tasmota_ips[self.devicename], self.parent.config["tasmota"]["password"], "Power %s" % payload)
            self.after(200, self.update_one_http)
        elif self.method == "Zigbee MQTT":
            self.parent.mqttc.publish(
                self.parent.config["zigbee"]["cmd_mqtt_topic"],
                json.dumps({"device": self.devicename, "send": {"power": int(payload)}}),
                qos = 1
            )
        elif self.method == "Omada SNMP":
            omada_client = Omada(self.parent.config_path)
            omada_client.login()
            profileId = omada_client.getProfileId(self.devicename)
            settings = omada_client.getProfileSettings(profileId)
            if settings is None:
                msgbox.showerror("Error", "HTTP GET request to the API returned null. TODO: Fix this!")
                return 
            settings['poe'] = payload
            omada_client.setProfileSettings(profileId, settings)
            omada_client.logout()
            del omada_client
        elif self.method == "Telnet":
            host = self.devicename.split(":")[0]
            port = self.devicename.split(":")[1]

            async def a_set_power(set_to):
                client = powerPakPython.telnetClient.TelnetClient(
                    host = host, username = self.parent.config.get("telnet", "username"), password = self.parent.config.get("telnet", "password")
                )
                print(await client.set_outlet_power(port, bool(int(payload))))

            asyncio.run(a_set_power(payload))

        msgbox.showinfo("Power Set", "Set '%s' device '%s' to '%s'" % (self.method, self.devicename, set_to))

    def update_one_http(self):
        self.parent.devices[self.devicename] = tasmota_query_to_fields(query_tasmota_power(
            self.parent.tasmota_ips[self.devicename], self.parent.config["tasmota"]["password"]
        ))
        self.update()

    def update(self):
        t = ""
        device_info = self.parent.devices[self.devicename]

        if device_info["on"] is None:
            self.btn_img.configure(image = self.parent.img_yellow)
        elif device_info["on"]:
            self.btn_img.configure(image = self.parent.img_green)
        elif device_info["on"] == False:
            self.btn_img.configure(image = self.parent.img_red)      

        if device_info["power"] is not None:
            t += "%iW " % device_info["power"]
        else:
            t += "?W "
        if device_info["current"] is not None:
            t += "%.2fA " % device_info["current"]
        else:
            t += "?A "
        if device_info["voltage"] is not None:
            t += "%iV" % device_info["voltage"]
        else:
            t += "?V"

        if "num_on" in device_info.keys():
            self.btn_img.configure(text = str(device_info["num_on"]))
        
        self.lbl_details.configure(text = t)

def tasmota_query_to_fields(query_results):
    def transform_power(p):
        if p == "ON":
            return True
        if p == "OFF":
            return False
        return p
    
    return {TASMOTA_TRANSFORMATIONS[k]: transform_power(v) for k, v in query_results.items() if k in TASMOTA_TRANSFORMATIONS.keys()}

def query_tasmota_power(host, password):
    return send_raw_tasmota_http(
        host, password, "Status 8"
    )["StatusSNS"]["ENERGY"] | send_raw_tasmota_http(
        host, password, "Power"
    )

def switch_mqtt_to_fields(mqtt_fields):
    def transform_power(k, v):
        if v == "enable(1)":
            return True
        if v == "disable(0)":
            return False
        
        if k == "tpPoeCurrent":
            return v / 1000
        else:
            return v

    return {OMADA_MQTT_TRANSFORMATIONS[k]: transform_power(k, v) for k, v in mqtt_fields.items() if k in OMADA_MQTT_TRANSFORMATIONS.keys()}

def send_raw_tasmota_http(host, password, command):
    req = requests.get("http://%s/cm" % host, params = {
        "cmnd": str(command),
        "user": "admin",
        "password": password
    }, timeout = 5)
    return req.json()

if __name__ == "__main__":
    places_to_look = [
        os.path.dirname(__file__),
        os.path.expanduser("~"),
        os.getcwd()
    ]

    for p in places_to_look:
        fp = os.path.join(p, "powerButtons.ini")
        if os.path.exists(fp):

            root = App(fp)
            root.mainloop()
            break

    print("Couldn't find a config file :c")
