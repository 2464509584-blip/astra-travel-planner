"use strict";

const demoCards = {
  train: { skill_name: "train_multi_segment", data: { segments: [
    { segment_id: "s1", from: "上海", to: "杭州", train_list: [
      { option_id: "G7317-0830", trainNo: "G7317", startTime: "08:30", endTime: "09:22", startStation: "上海虹桥", endStation: "杭州东", seatType: "二等座", price: 79 },
      { option_id: "G7505-0941", trainNo: "G7505", startTime: "09:41", endTime: "10:39", startStation: "上海虹桥", endStation: "杭州东", seatType: "二等座", price: 87 }
    ] }
  ] } },
  flight: { skill_name: "flight_multi_segment", data: { segments: [
    { segment_id: "s1", from: "北京", to: "杭州", flight_list: [
      { option_id: "CA1702-0900", flight_no: "CA1702", dep_time: "09:00", arr_time: "11:15", dep_airport: "北京首都", arr_airport: "杭州萧山", price: 550 },
      { option_id: "HU7277-1030", flight_no: "HU7277", dep_time: "10:30", arr_time: "12:45", dep_airport: "北京首都", arr_airport: "杭州萧山", price: 620 }
    ] }
  ] } },
  driving: { skill_name: "driving_multi_segment", data: { segments: [
    { segment_id: "s1", from: "上海", to: "杭州", ok: true, distance_km: 176, duration_text: "2 小时 30 分", summary: "经沪昆高速" }
  ] } },
  hotel: { skill_name: "hotel_multi_segment", data: { segments: [
    { segment_id: "h1", city: "杭州", mode: "hotel", hotel_list: [
      { hotel_id: "h1-1", hotelName: "湖滨旅居酒店", pricePerNight: 298, totalPrice: 298, address: "湖滨步行街附近" },
      { hotel_id: "h1-2", hotelName: "运河畔假日酒店", pricePerNight: 358, totalPrice: 358, address: "拱宸桥附近" }
    ] }
  ] } }
};

const demoPlan = {
  title: "杭州两日游",
  itinerary_list: [
    { day: "第一天 · 漫步西湖", itinerary: [
      { time: "上午", scenic_spots_list: [{ toponym: "湖滨步行街", toponym_desc: "从湖滨步行街出发，沿湖慢慢走到断桥。", toponym_image: "assets/west-lake.webp" }] },
      { time: "下午", scenic_spots_list: [{ toponym: "苏堤", toponym_desc: "沿苏堤步行，天气合适时在湖边看日落。" }] }
    ] },
    { day: "第二天 · 大运河", itinerary: [
      { time: "上午", scenic_spots_list: [{ toponym: "拱宸桥", toponym_desc: "从桥西历史街区出发，逛小河直街和运河边的街巷。" }] }
    ] }
  ]
};

