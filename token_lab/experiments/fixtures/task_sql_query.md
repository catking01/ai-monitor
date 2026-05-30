# 测试任务

根据以下数据库 schema，编写 SQL 查询"每个部门工资最高的员工姓名和工资"：

```sql
CREATE TABLE employees (
    id INT PRIMARY KEY,
    name VARCHAR(100),
    salary DECIMAL(10,2),
    department_id INT
);

CREATE TABLE departments (
    id INT PRIMARY KEY,
    name VARCHAR(100)
);
```

请以 JSON 格式输出查询和解释。
