import json, time, uuid
from datetime import date,timedelta
import httpx

SCHEDULER="http://127.0.0.1:8000"
BOOKING="http://127.0.0.1:8001"
TOTAL=50

def percentile(values,p):
    ordered=sorted(values)
    return ordered[max(0,min(len(ordered)-1,round((p/100)*(len(ordered)-1))))]

def main():
    with httpx.Client(timeout=120) as client:
        for n in range(1,TOTAL+1):
            room_id=f"R{n:03d}"
            for attempt in range(30):
                r=client.post(f"{BOOKING}/rooms",json={"id":room_id,"building":"Engineering","capacity":500})
                if r.status_code in (201,409): break
                if r.status_code < 500: raise RuntimeError(f"Room seed failed: {r.status_code} {r.text}")
                time.sleep(min(2.0, 0.1 * (2 ** attempt)))
            else:
                raise RuntimeError(f"Room seed failed after retries: {r.status_code} {r.text}")
        durations=[]; counts={}; successful=[]
        for n in range(1,TOTAL+1):
            rid=str(uuid.uuid4())
            start=8+((n-1)%10)
            payload={"exam_id":f"EXAM-{n:03d}","course_code":"BSWE4123",
                     "day":(date.today()+timedelta(days=7)).isoformat(),
                     "start_hour":start,"end_hour":start+1,"students_count":100}
            t=time.perf_counter()
            response=client.post(f"{SCHEDULER}/exams",json=payload,headers={"X-Request-ID":rid})
            elapsed=(time.perf_counter()-t)*1000
            durations.append(elapsed); counts[str(response.status_code)]=counts.get(str(response.status_code),0)+1
            if response.status_code in (200,201): successful.append(rid)
            print(json.dumps({"event":"load_test_result","request_id":rid,"exam_id":payload["exam_id"],
                              "status_code":response.status_code,"duration_ms":round(elapsed,2)}))
        print("\n=== SUMMARY ===")
        print(f"Total requests: {TOTAL}")
        print("Status counts:",json.dumps(counts))
        print(f"p50_ms: {percentile(durations,50):.2f}")
        print(f"p95_ms: {percentile(durations,95):.2f}")
        print("Successful request IDs (inspect both service logs):")
        for rid in successful: print(rid)

if __name__=="__main__": main()
